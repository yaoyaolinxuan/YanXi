// Exercise position persistence without a browser or a workbench server.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import vm from "node:vm";

const script = readFileSync(new URL("../../frontend/reading/position.js", import.meta.url), "utf8");
const blocks = [{id: "p1-b1", page: 1}, {id: "p2-b1", page: 2, en: "local document"}];
function reader(cache) {
  const nodes = new Map();
  function querySelector(key) {
    if (!nodes.has(key)) nodes.set(key, {dataset: {}, setAttribute() {}});
    return nodes.get(key);
  }
  const ctx = {
    document: {querySelector},
    localStorage: {getItem: key => cache.get(key), setItem: (key, value) => cache.set(key, value)},
    ResizeObserver: class { observe() {} },
  };
  vm.runInNewContext(script, ctx);
  const jumps = [];
  const locations = [];
  const position = ctx.createReadingPosition(id => jumps.push(id), id => locations.push(id));
  return {position, jumps, locations, start: querySelector("#reading-start"), meter: querySelector("#reading-meter")};
}

test("a reader position belongs only to the active workspace, paper and PDF edition", () => {
  const cache = new Map();
  const {position, jumps, locations, start, meter} = reader(cache);
  position.update("scope-a", blocks);
  position.section(false);
  position.track("p1-b1", 2);
  assert.equal(cache.size, 0);
  position.section(true);
  position.track("p2-b1", 2);
  assert.deepEqual(locations, ["p2-b1"]);
  assert.equal(meter.value, 2);
  assert.equal(position.current.id, "p2-b1");
  assert.equal(position.current.page, 2);
  assert.equal(cache.size, 1);
  assert.deepEqual(JSON.parse(cache.get("yanxi.reading.v1.scope-a")), {id: "p2-b1", page: 2});
  assert.equal(reader(cache).position.update("scope-a", blocks), "p2-b1");
  assert.equal(position.update("scope-b", blocks), undefined);
  assert.equal(meter.value, 0);
  assert.equal(position.current, undefined);
  start.onclick();
  assert.deepEqual(jumps, ["p1-b1"]);
  assert.equal(position.update("scope-a", [blocks[0], {id: "p2-b3", page: 2}]), "p2-b3");
});

test("no persistent position without a source edition, including storage failures", () => {
  for (const cache of [new Map(), null]) {
    const {position, locations} = reader(cache);
    position.update(cache ? null : "scope", blocks);
    position.section(true);
    position.track("p2-b1", 2);
    assert.deepEqual(locations, ["p2-b1"]);
    if (cache) assert.equal(cache.size, 0);
  }
});
