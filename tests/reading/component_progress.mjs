// Run with node --test tests/reading/component_progress.mjs.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import vm from "node:vm";

const script = readFileSync(new URL("../../frontend/reading/component-progress.js", import.meta.url), "utf8");
function panel(api) {
  const nodes = {};
  const $ = key => nodes[key] ??= {hidden:true, dataset:{}};
  let next, refreshes = 0;
  const ctx = {api, $, AbortSignal, paperId:"doc", paperPath:"/papers/doc", detailTools:null,
    watchJob:() => refreshes++, setTimeout:fn => { next = fn; }, clearTimeout:() => { next = null; }};
  vm.runInNewContext(script, ctx);
  return {
    progress:$("#component-progress"), error:$("#component-error"), retry:$("#component-retry"),
    show:(state, finished = true) => ctx.watchComponentProgress(
      {reading_scope:"v1", component_extraction:state}, {finished}),
    poll:() => next(), refreshes:() => refreshes,
  };
}

test("pending, queued, running, failed and successful methods remain separate from the AI text", async () => {
  const responses = [{status:"running"}, {status:"failed", error:"离线测试"}, {status:"done", added:2}];
  let attempts = 0;
  const {show, poll, retry, error, progress} = panel(async (path, body) => {
    if (path === "/component-jobs") {
      assert.deepEqual([...body.paper_ids], ["doc"]);
      attempts++;
      return {queued:1};
    }
    assert.equal(path, "/papers/doc/component-job");
    return {reading_scope:"v1", component_extraction:responses.shift()};
  });
  show(null);
  assert.ok(progress.hidden && retry.hidden && error.hidden);
  show({status:"pending"}, false);
  assert.ok(retry.disabled);
  show({status:"queued"});
  assert.match(progress.textContent, /排队/);
  await poll();
  assert.match(progress.textContent, /提取中/);
  assert.ok(retry.hidden);
  await poll();
  assert.match(error.textContent, /离线测试/);
  assert.ok(!error.hidden && !retry.hidden && !retry.disabled);
  const started = retry.onclick();
  await retry.onclick();
  await started;
  assert.equal(attempts, 1);
  assert.match(progress.textContent, /新增 2 个/);
  assert.ok(retry.hidden && error.hidden);
  show({status:"done", added:0, count:3});
  assert.match(progress.textContent, /无新增/);
});

test("ignore late responses after navigation and reload the reader if the PDF changed", async () => {
  let resolve;
  const {show, poll, refreshes, progress} = panel(() => new Promise(done => { resolve = done; }));
  show({status:"running"});
  const old = poll();
  show({status:"queued"});
  resolve({reading_scope:"v1", component_extraction:{status:"done", added:1}});
  await old;
  assert.equal(progress.dataset.state, "queued");
  const replaced = poll();
  resolve({reading_scope:"v2", component_extraction:{status:"done", added:3}});
  await replaced;
  assert.ok(progress.hidden);
  assert.equal(refreshes(), 1);
});

test("network loss never turns a running job into a success or failure", async () => {
  let requests = 0;
  const {show, poll, retry, progress} = panel(async () => {
    if (++requests === 1) throw new Error("offline");
    return {reading_scope:"v1", component_extraction:{status:"done", added:1}};
  });
  show({status:"running"});
  await poll();
  assert.equal(progress.dataset.state, "unknown");
  assert.ok(retry.hidden);
  await poll();
  assert.equal(progress.dataset.state, "done");
});
