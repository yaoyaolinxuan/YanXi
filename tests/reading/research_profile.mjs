import assert from "node:assert/strict";
import {test} from "node:test";
import {getInsight} from "../../frontend/reading/research-topics.js";
import {getEvidence} from "../../frontend/reading/research-data.js";

test("an unconfigured workbench is neutral and filter terms follow the current profile", t => {
  t.after(() => { delete globalThis.YanXiProfile; });
  const paper = {title:"Article on public parks", abstract:"A series of oral interviews."};
  assert.equal(getInsight(paper).hasKeywords, false);
  globalThis.YanXiProfile = {keywords:["art", "Public Parks"]};
  assert.deepEqual(getInsight(paper).matches, ["Public Parks"]);
  assert.equal(getInsight(paper).relevance, 30);
  globalThis.YanXiProfile.keywords = ["interviews"];
  assert.equal(getInsight(paper).relevance, 20);
  globalThis.YanXiProfile.keywords = ["社群"];
  assert.equal(getInsight(paper).relevance, 0);
  assert.deepEqual(getInsight(paper, {method:"社群抽样"}).matches, ["社群"]);
});

test("newly extracted methods refresh a previously cached reading card", async t => {
  let calls = 0;
  const paper = {id:"paper:one", block_count:1, has_fulltext:true,
    component_extraction:{status:"running", count:0}};
  t.mock.method(globalThis, "fetch", async (url, options) => {
    calls++;
    assert.equal(url, "/api/reading/papers/paper%3Aone");
    assert.equal(options.mode, "same-origin");
    const components = calls === 1 ? [] : [{id:"c1", paper_id:paper.id, name:"访谈对象筛选"}];
    return {ok:true, json:async () => ({blocks:[{id:"p1-b1", page:1}], components})};
  });
  assert.equal((await getEvidence(paper)).components.length, 0);
  await getEvidence(paper);
  assert.equal(calls, 1);
  paper.component_extraction = {status:"done", count:1};
  assert.equal((await getEvidence(paper)).components[0].name, "访谈对象筛选");
  assert.equal(calls, 2);
});
