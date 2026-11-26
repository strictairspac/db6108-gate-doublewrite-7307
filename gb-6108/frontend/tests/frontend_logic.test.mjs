// 前端纯逻辑测试：路由解析与配置校验。运行：node tests/frontend_logic.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

globalThis.location = {hash: ""};
const { activeRoute, routes } = await import("../src/router/router.js");
const { validateConfig } = await import("../src/types/workbench.js");

test("routes contain the new collection module between cases and runs", () => {
  assert.deepEqual(routes, ["overview", "cases", "collection", "runs", "evidence"]);
});

test("parses a collection id route", () => {
  location.hash = "#collection/7";
  const route = activeRoute();
  assert.equal(route.name, "collection");
  assert.equal(route.id, 7);
  assert.equal(route.caseId, null);
});

test("parses a collection case-selection route", () => {
  location.hash = "#collection/case/3";
  const route = activeRoute();
  assert.equal(route.name, "collection");
  assert.equal(route.caseId, 3);
  assert.equal(route.id, null);
});

test("falls back to overview for an unknown route and keeps numeric ids", () => {
  location.hash = "#evidence/12";
  assert.deepEqual(activeRoute(), {name: "evidence", id: 12, caseId: null});
  location.hash = "#unknown/9";
  assert.equal(activeRoute().name, "overview");
});

test("validateConfig requires five modules and an integer default parameter", () => {
  const base = {title: "t", default_parameter: 6, modules: ["a", "b", "c", "d", "e"]};
  assert.equal(validateConfig(base), base);
  assert.throws(() => validateConfig({...base, modules: ["a", "b", "c", "d"]}), /不完整/);
  assert.throws(() => validateConfig({...base, default_parameter: 1.5}), /不完整/);
  assert.throws(() => validateConfig({...base, title: ""}), /不完整/);
});
