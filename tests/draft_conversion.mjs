// The Python runner supplies an isolated copy of the production module and fixture.
import assert from "node:assert/strict";
import {assertPublicFigure,hasPrivateSetting,serialize,serializeBlocks,bibTeX,figureSnippet,sourceClipText} from "./draft-serialize.js";

const original=JSON.stringify(snapshot);
const tex=serialize("full","tex",snapshot);
assert.equal(tex.errors.length,0);
assert.equal(tex.mixed.length,1);
assert(tex.mixed[0].includes("实验 · 第 8 块"));
assert(tex.mixed[0].includes("子节 · 第 16 块"));
assert(tex.text.includes("50\\%\\_A \\& B \\cite{ref_demo} 以 $x_i^2$ 计算。"));
assert(tex.text.includes("\\bibliography{references}"));
assert(tex.bib.includes("A\\_\\{B\\} \\& C"));
assert(tex.bib.includes("A \\& B and K. \\{C\\}"));
assert(tex.text.includes(figureSnippet("Edited_42%","tex")));
assert.equal(tex.figures.length,1);
assert.deepEqual(tex.keys,["ref_demo","ref_other"]);
assert.equal(tex.bib.match(/@article/g).length,2);
assert(!(tex.text+tex.bib+tex.sources).includes("PRIVATE"));
assert(!tex.text.includes("数据手改"));
assert(tex.sources.includes("素材 25"));
assert.deepEqual(new Set(tex.packages),new Set(["amsmath","amssymb","graphicx"]));

const section=serialize({type:"section",index:1},"md",snapshot);
assert(section.body.startsWith("# 实验"));
assert(section.body.includes("## 子节"));
assert(section.body.includes("| SiteA | Ours | 0.342 |"));
assert(section.body.includes("50%_A & B [@ref_demo] 以 $x_i^2$ 计算。"));
assert(!section.body.includes("只在整稿"));
assert.deepEqual(section.keys,["ref_demo"]);
const item=serialize({type:"item",index:15},"tex",snapshot);
assert(item.body.includes("\\begin{tabular}"));
assert(!item.body.includes("\\documentclass"));
assert.deepEqual(item.keys,[]);
assert.equal(item.figures.length,0);
assert.equal(item.mixed.length,0);
assert.equal(JSON.stringify(snapshot),original);
assert.throws(()=>serialize({type:"section",index:3},"tex",snapshot));

const noCites=serialize("full","tex",{...snapshot,blocks:snapshot.blocks.filter(b=>b.kind!=="citation")});
assert.equal(noCites.bib,"");
assert(!noCites.text.includes("\\bibliography"));
const cite=snapshot.blocks[3];
const missing={...cite,entry:{title:"Title only",authors:[]}};
const partial=serialize("full","tex",{blocks:[missing]});
assert(partial.bib.startsWith("@misc{ref_demo,"));
assert(partial.warnings[0].includes("作者"));
assert.equal(bibTeX(missing),partial.bib);
for (const conflict of [
  {...cite,paper_id:"different"},
  {...cite,citekey:"ref_2"},
  {...cite,entry:{...cite.entry,title:"Conflict"}},
  {...cite,entry:{title:"",year:0}},
]) {
  const result=serialize("full","tex",{blocks:[cite,conflict]});
  assert(result.errors.length);
  assert.equal(result.bib,"");
  assert(!result.text.includes("\\cite{"));
  assert(result.text.includes("待补引用"));
}
const plain=serialize("full","tex",{blocks:[{kind:"text",text:"$50\\input{xyz}"}]});
assert(plain.body.includes("\\$50\\textbackslash{}input\\{xyz\\}"));
assert.equal(plain.packages.length,0);
for (const latex of ["\\input{secret}","\\frac{1}{","\\def\\x{1}"]) {
  const bad=serialize("full","tex",{blocks:[{kind:"formula",display:false,latex}]});
  assert.equal(bad.errors.length,1);
  assert(!bad.text.includes(latex));
  assert.throws(()=>serializeBlocks([{kind:"formula",display:true,latex}],"md"));
}
const outline=[{kind:"heading",title:"一",level:1},{kind:"heading",title:"二",level:2}];
assert.equal(serializeBlocks(outline,"md",{title:"主题"}),"# 主题\n\n## 一\n\n### 二");
assert(serializeBlocks(outline,"tex").includes("\\subsection{二}"));
const card={paper_name:"Paper",page:3,note:"PRIVATE",paper_id:"p3",
  template:{original:"Original",excerpt:"翻译"},source_url:"https://example.com/p.pdf?token=PRIVATE#page=3"};
const clip=sourceClipText(card);
assert(clip.includes("Original") && clip.includes("第 3 页") && clip.includes("https://example.com/p.pdf#page=3"));
assert(!clip.includes("翻译") && !clip.includes("PRIVATE"));
assert(sourceClipText({...card,paper_id:"arxiv:2301.00001"}).includes("https://arxiv.org/abs/2301.00001"));
assert(sourceClipText({...card,paper_id:"openreview:ab_12"}).includes("https://openreview.net/forum?id=ab_12"));
assert(!sourceClipText({...card,paper_id:"local:x",source_url:"file:///C:/PRIVATE/test.pdf"}).includes("PRIVATE"));
const legacy=serialize("full","tex",{blocks:[
  {kind:"paper_outline",card,content:{steps:[{heading:"A",prompt:"改写后的旧文"}]}},
  {kind:"experiment_idea",card,content:{question:"历史问题",comparisons:[],controls:[],metrics:[]}},
  {kind:"reference",card,content:{text:"用户摘录"}},
]});
assert(legacy.body.includes("改写后的旧文") && legacy.body.includes("历史问题"));
assert(legacy.body.includes("用户摘录") && legacy.body.includes("第 3 页"));
assert(!legacy.body.includes("PRIVATE"));
assert(legacy.warnings.some(w=>w.includes("正式引用")));
assert.equal(legacy.bib,"");
const redacted=serialize("full","tex",{blocks:[
  {kind:"reference",card:{paper_id:"p",note:"PRIVATE"},content:{text:"PRIVATE"}},
  {kind:"experiment_note",note_type:"setup",text:"实验配置为 API_KEY = PRIVATE"},
]});
assert(!redacted.body.includes("PRIVATE"));
assert(redacted.errors.length && redacted.warnings.length);
const runBlock={kind:"experiment_note",text:"结果",source:"run",experiment_id:"run-id",run_id:"R123"};
const runs=serialize("full","tex",{blocks:[{...runBlock,version:350},{...runBlock,version:20}]});
assert.equal(runs.mixed.length,1);
assert(runs.mixed[0].includes("运行 R123"));
assert(!runs.mixed[0].includes("第 350 版"));
for (const plain of [
  "x:\\frac{1}{n}\\sum_{i=1}^{n}(y_i-\\hat{y}_i)^2", "\\begin{tabular}{ll} x & y \\\\ \\hline",
  "https://arxiv.org/abs/2301.00001", "https://example.com/opt/v2/data.csv", "figures/figure-001.png",
  "结果为 A/B", "arXiv:2301.00001", "\\includegraphics{figures/figure-001.png}",
]) assert.equal(hasPrivateSetting(plain),false,plain);
for (const secret of [
  "model= C:\\Users\\ada\\private", "E:/Work/private", "cwd=/opt/v2/private.csv", "API_KEY=private",
  "模型位于/home/ada/private", "\\\\nas\\private", "file:///C:/private", "目录 /build/v2/private",
]) {
  assert.equal(hasPrivateSetting(secret),true,secret);
  for (const block of [
    {kind:"experiment_note",note_type:"analysis",text:secret},
    {kind:"experiment_note",note_type:"setup",text:secret},
    {kind:"experiment_table",columns:["Model"],cells:[[secret]]},
    {kind:"experiment_table",columns:[secret],cells:[["Model"]]},
    {kind:"chart",spec:{title:secret}},
    {kind:"chart",edits:{legend:{text:secret}}},
    {kind:"chart",svg:"<svg><text>"+secret+"</text></svg>"},
    {kind:"figure_layout",edits:{title:{text:secret}}},
  ]) {
    const r=serialize("full","tex",{blocks:[block]});
    assert(r.errors.length && r.text.includes("待补"));
    assert(!r.text.includes("private"));
    assert(!r.figures.length);
    assert.throws(()=>serializeBlocks([block],"md"));
  }
  assert.throws(()=>figureSnippet(secret));
  assert.throws(()=>assertPublicFigure("<svg><text>"+secret+"</text></svg>"));
}
assert.throws(()=>assertPublicFigure("<svg><text>&#47;opt/PRIVATE</text></svg>"));
const oldCard={paper_id:"p3",note:"PRIVATE",template:{excerpt:"盲测结果"}};
assert(sourceClipText(oldCard,"md","盲测结果").includes("请核对原文"));
assert(sourceClipText(oldCard,"md","").includes("请核对原文"));
assert(sourceClipText({template:{}},"md","").includes("未提取出原文"));
const editedClip=serialize("full","tex",{blocks:[{kind:"reference",card:oldCard,content:{text:"PRIVATE，新补的内容"}}]});
assert(editedClip.body.includes("新补的内容") && !editedClip.body.includes("PRIVATE"));
assert(editedClip.warnings.some(w=>w.includes("个人备注")));
