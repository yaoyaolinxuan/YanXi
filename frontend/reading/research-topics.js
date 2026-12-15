import {meaningful} from "./research-data.js";

const normalize = text => String(text || "").normalize("NFKC").toLowerCase().replace(/\s+/g, " ").trim();

function mentions(text, term) {
  const keyword = normalize(term);
  if (!keyword) return false;
  // Keep Latin abbreviations such as "art" from matching parts of "article".
  const boundary = char => !char || !/[a-z0-9]/i.test(char);
  for (let i = text.indexOf(keyword); i >= 0; i = text.indexOf(keyword, i + 1)) {
    if ((boundary(keyword[0]) || boundary(text[i - 1])) &&
        (boundary(keyword.at(-1)) || boundary(text[i + keyword.length]))) return true;
  }
  return false;
}

export function getInsight(paper, evidence = {}) {
  const keywords = globalThis.YanXiProfile?.keywords || [];
  const title = normalize([paper.title, paper.short_name].filter(Boolean).join(" "));
  const abstract = paper.abstract || (paper.openalex?.matches_catalog && paper.openalex.abstract) || "";
  const content = normalize([abstract, evidence.problem, evidence.method, evidence.findings]
    .filter(meaningful).join(" "));
  const heading = keywords.filter(term => mentions(title, term));
  const matches = keywords.filter(term => heading.includes(term) || mentions(content, term));
  const source = abstract ? "论文摘要" : paper.contribution ? "前沿导读" : paper.reason ? "选读提示" : "题录";
  const method = [paper.contribution, abstract, paper.reason].find(meaningful) || "";
  const relevance = heading.length ? 30 : matches.length ? 20 : 0;
  const why = !keywords.length ? "未设置关键词，按现有资料的完整程度评估。"
    : heading.length ? "题名匹配「" + heading.join("、") + "」。"
    : matches.length ? "摘要或有出处的精读内容匹配「" + matches.join("、") + "」。"
    : "当前题名和可用摘要未匹配研究关键词。";
  const idea = paper.inspiration || (matches.length
    ? "作者如何界定「" + matches[0] + "」？对照原文，记录这一概念的适用范围。"
    : evidence.findings ? "找出支持主要发现的材料，并记录作者说明的适用条件。"
    : method ? "核对研究对象与取材范围，看看哪些论证步骤可以借鉴。"
    : "先从摘要确定研究问题，再核对结论所依据的材料。");
  return {matches, method: method.length > 145 ? method.slice(0, 145) + "…" : method,
    idea, why, relevance, hasKeywords: Boolean(keywords.length), source};
}
