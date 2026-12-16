// Run with node --test tests/frontend/local_api.mjs. No network requests are made.
import assert from "node:assert/strict";
import test from "node:test";
import {localFetch} from "../../frontend/library/js/local-api.js";

const disconnected = async () => { throw new TypeError("offline"); };
for (const [platform, navigator, hint] of [
  ["Windows", {userAgentData:{platform:"Windows"}}, /双击.*scripts.*「启动研析\.cmd」/],
  ["macOS", {userAgentData:{platform:"macOS"}}, /双击.*scripts.*「启动研析\.command」/],
  ["MacIntel", {platform:"MacIntel"}, /双击.*scripts.*「启动研析\.command」/],
  ["Win32", {platform:"Win32"}, /双击.*scripts.*「启动研析\.cmd」/],
  ["Linux", {platform:"Linux x86_64"}, /项目目录.*\.venv\/bin\/python -m backend\.workbench --open/],
]) {
  test("8780 on " + platform, async () => {
    Object.defineProperty(globalThis, "navigator", {value:navigator, configurable:true});
    globalThis.location = {port:"8780"};
    globalThis.fetch = disconnected;
    await assert.rejects(localFetch("/api/library/drafts"), hint);
  });
}

test("other ports keep the generic hint", async () => {
  globalThis.location = {port:"8781"};
  globalThis.fetch = disconnected;
  await assert.rejects(localFetch("/"), {message:"无法连接研析。请重新启动本地服务后重试。"});
});

test("AbortError is rethrown unchanged", async () => {
  globalThis.location = {port:"8780"};
  const abort = new DOMException("cancelled", "AbortError");
  globalThis.fetch = async () => { throw abort; };
  await assert.rejects(localFetch("/"), error => error === abort);
});
