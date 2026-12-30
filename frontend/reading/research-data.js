export const meaningful = value => typeof value === "string" && Boolean(value.trim())
  && !/^(?:论文未报告|未报告|暂无|未提供|未说明|未知|N\/A)[。.]?$/i.test(value.trim());

const cache = new Map();
let library;
const compact = text => (text || "").replace(/\s+/g, " ").trim();
const key = text => compact(text).toLowerCase().replace(/\s+/g, "");

async function read(path) {
  const response = await fetch(path, {mode: "same-origin"});
  if (!response.ok) throw new Error(String(response.status));
  return response.json();
}

// Papers without reading blocks can still have components in the team library.
// A single catalog request serves all of those papers, including concurrent calls.
function libraryFor(paper) {
  if (typeof paper.has_fulltext !== "boolean") return [];
  library ??= read("/api/library/components").catch(error => {
    library = null;
    throw error;
  });
  return library.then(rows => rows.filter(row => row.paper_id === paper.id));
}

function build(paper, data) {
  const blocks = new Map((data.blocks || []).map(block => [block.id, block]));
  const shared = new Map([...blocks.values()].filter(b => b.shared_id).map(b => [b.shared_id, b]));
  const items = data.summary?.items || [];
  const item = field => items.find(row => row.field === field && meaningful(row.text)
    && row.sources?.some(id => blocks.has(id)));
  const highlights = [];
  const components = new Map();
  const saved = new Map();
  for (const row of data.components || []) {
    if (!row.name || row.paper_id !== paper.id) continue;
    // Prefer a passage collected directly from the paper.
    if (!saved.has(key(row.name)) || row.provenance === "reading") saved.set(key(row.name), row);
  }

  function cite(label, block) {
    if (!block) return {};
    const ref = {blockId: block.id, page: block.page};
    if (!highlights.some(h => h.blockId === block.id)) highlights.push({label, ...ref});
    return ref;
  }

  for (const [id, row] of saved) {
    const {name, io, formula, procedure, scope, transfer, limits, assumption, origin, provenance} = row;
    const ref = row.source_refs?.[0];
    // A library block_id may refer to a different segmentation of this PDF.
    // A shared identifier or the actual excerpt is needed for a reading link.
    const block = shared.get(ref?.block_id) || (ref?.excerpt && [...blocks.values()].find(b =>
      b.page === ref.page && key(b.en).includes(key(ref.excerpt))));
    components.set(id, {
      name, io, formula, procedure, scope, transfer, limits, assumption, origin, provenance,
      componentId: provenance ? row.id : undefined,
      description: procedure || row.problem || io || "",
      page: ref?.page,
      ...cite(name, block || (!provenance && blocks.get(row.sources?.[0]))),
    });
  }

  const findings = item("result")?.text;
  const limitation = item("limitation")?.text || item("cost")?.text;
  const labels = {problem: "研究问题", method: "方法", novelty: "主要贡献", result: "研究发现", cost: "投入与约束"};
  for (const entry of items) {
    if (!meaningful(entry.text)) continue;
    const block = entry.sources?.map(id => blocks.get(id)).find(Boolean);
    if (block) cite(labels[entry.field] || "论文摘要", block);
  }

  const firstPage = [...blocks.values()].filter(b => b.page === 1);
  const heading = firstPage.findIndex(b => /^(abstract|摘要)$/i.test(compact(b.en || b.zh)));
  const abstract = firstPage.slice(heading + 1).find(b => b.kind === "text" && compact(b.zh).length > 60);
  const firstSentence = compact(abstract?.zh).match(/^.{1,120}?[。！？]/u)?.[0];
  const summary = item("method")?.text || item("problem")?.text ||
    firstSentence || [...components.values()].find(c => c.description)?.description || paper.title || "";
  const source = blocks.size ? (saved.size ? "论文原文与组件库" : "论文原文") : saved.size ? "组件库" : "论文题录";
  return {summary, problem: item("problem")?.text, method: item("method")?.text, components: [...components.values()], highlights, findings, limitation, source, hasBlocks: !!blocks.size};
}

export async function getEvidence(paper) {
  if (Array.isArray(paper.blocks)) return build(paper, paper);
  if (!paper.id || globalThis.location?.protocol === "file:") return build(paper, {});
  const token = JSON.stringify([paper.id, paper.block_count, paper.has_fulltext,
    paper.component_extraction?.status, paper.component_extraction?.count]);
  if (!cache.has(token)) {
    const request = paper.block_count > 0 || (paper.block_count == null && paper.has_fulltext === true)
      ? read("/api/reading/papers/" + encodeURIComponent(paper.id))
      : Promise.resolve(libraryFor(paper)).then(components => ({components}));
    cache.set(token, request.then(data => build(paper, data)).catch(() => {
      cache.delete(token);
      return build(paper, {});
    }));
  }
  return cache.get(token);
}
