// 采集封存页 DOM 渲染测试：最小 DOM 替身 + fetch 桩，驱动真实页面模块。
// 运行：node tests/collection_page.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

// ---------- 最小 DOM ----------
class FakeNode {
  constructor(tag) {
    this.tag = tag; this.attrs = {}; this.children = []; this.listeners = {};
    this.style = {}; this.disabled = false; this._text = "";
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); }
  append(...kids) { for (const k of kids.flat(Infinity)) if (k != null && k !== false) this.children.push(k); }
  replaceChildren(...kids) { this.children = kids.flat(Infinity).filter(Boolean); }
  querySelector(sel) { return walk(this).find(n => n.attrs.id === sel.slice(1) || n.attrs.class?.split(" ").includes(sel.slice(1))) || null; }
  get textContent() {
    const parts = [];
    if (this._text) parts.push(this._text);
    for (const child of this.children) {
      if (typeof child === "string") parts.push(child);
      else parts.push(child.textContent);
    }
    return parts.join(" ");
  }
  set textContent(v) { this._text = v; }
  get childNodes() { return this.children; }
  click() { (this.listeners.click || []).forEach(fn => fn({preventDefault() {}, target: this})); }
}
function walk(node, acc = []) {
  if (!(node instanceof FakeNode)) return acc;
  acc.push(node);
  node.children.forEach(c => walk(c, acc));
  return acc;
}
globalThis.Node = FakeNode;
const fakeDocument = {
  createElement: tag => new FakeNode(tag),
  querySelector: () => null,
};
globalThis.document = fakeDocument;
globalThis.location = {hash: "#collection/1"};
globalThis.sessionStorage = {getItem: () => null, setItem() {}, removeItem() {}};

// ---------- fetch 桩 ----------
const manifest = [
  {page: "N1-021", durable_generation: 8, original_checksum: "a".repeat(64)},
  {page: "N1-022", durable_generation: 4, original_checksum: "b".repeat(64)},
];
const detailOpen = {
  collection: {id: 1, code: "COL-1", case_id: 9, case_title: "北一闸", status: "open",
    parameter: 6, manifest, snapshot: null, sealed_at: null, sealed_by: null},
  progress: [
    {"页号": "N1-021", "持久代": 8, "采集状态": "待补", "目标区": "待补", "双写区": "待补", "冲突说明": null},
    {"页号": "N1-022", "持久代": 4, "采集状态": "已隔离", "目标区": "第4代·校验通过", "双写区": "待补", "冲突说明": "target 不同字节"},
  ],
  preview: [
    {"页号": "N1-021", "即时判定": "待补", "判定依据": "shadow 副本未到"},
    {"页号": "N1-022", "即时判定": "隔离", "判定依据": "同位置不同字节"},
  ],
  pending_deliveries: [{page: "N1-021", area: "target"}],
};
const snapshot = {
  sealed_at: 1700, sealed_by: "operator",
  summary: "封存 2 页：修复 1 页，原页通过 0 页，隔离 1 页，待补 0 页。",
  metrics: {"已修复": 1, "原页通过": 0, "隔离页": 1, "待补页": 0},
  rows: [
    {"页号": "N1-021", "持久代": 8, "原校验值": "a".repeat(64),
      "目标区": {代次: 8, 校验: "损坏", 字节数: 10, 送达时间: 1, 指纹: "f1"},
      "双写区": {代次: 8, 校验: "通过", 字节数: 10, 送达时间: 2, 指纹: "f2"},
      "判定": "从双写区修复", "判定依据": "双写页达到持久线", "读取文本": "GATE21 ok"},
    {"页号": "N1-022", "持久代": 4, "原校验值": "b".repeat(64),
      "目标区": "空槽", "双写区": "待补", "判定": "隔离",
      "判定依据": "同位置封存前出现不同字节", "读取文本": null},
  ],
};
const state = {sealed: false};
globalThis.fetch = async (url, opts = {}) => {
  const path = url.replace("/api", "");
  let body = {};
  if (path === "/cases") body = [{id: 9, code: "GT-N1-1124", title: "北一闸", payload: {pages: []}}];
  else if (path === "/collections") body = [{id: 1, code: "COL-1"}];
  else if (path === "/collections/1") body = state.sealed
    ? {...detailOpen, collection: {...detailOpen.collection, status: "sealed", snapshot}} : detailOpen;
  else if (path === "/collections/1/deliveries" && !opts.method) body = {deliveries: []};
  else if (path === "/collections/1/deliveries") body = {outcome: "duplicate", message: "幂等忽略"};
  else if (path === "/collections/1/seal") { state.sealed = true; body = {status: "sealed"}; }
  else body = {};
  return {ok: true, json: async () => body, blob: async () => ({})};
};
// 保留真实的异步 setTimeout（页面内部用它做送达节流）。
const realSetTimeout = globalThis.setTimeout;
globalThis.setTimeout = realSetTimeout;

const config = {title: "t", default_parameter: 6, modules: ["启闭值守", "故障页清单", "采集封存", "双写复核", "修复隔离单"]};
const user = {role: "operator"};
const { collectionPage } = await import("../src/pages/collection.js");

test("open collection renders manifest rows with pending and isolated states", async () => {
  const page = await collectionPage(config, user, {id: 1, caseId: null});
  const text = page.textContent;
  assert.match(text, /N1-021/);
  assert.match(text, /待补/);
  assert.match(text, /已隔离/);
  assert.match(text, /建立采集单|乱序送达全部副本/);
});

test("manual delivery form exposes page, area, generation, checksum and empty slot", async () => {
  const page = await collectionPage(config, user, {id: 1, caseId: null});
  const inputs = walk(page).filter(n => n.tag === "input").map(n => n.attrs.name);
  for (const name of ["page", "generation", "checksum", "data_hex", "empty"]) assert.ok(inputs.includes(name), name);
});

test("after sealing, the repair/isolation sheet shows per-page verdict and basis", async () => {
  state.sealed = false;
  const page = await collectionPage(config, user, {id: 1, caseId: null});
  const sealBtn = walk(page).find(n => n.tag === "button" && n.textContent.includes("封存证据"));
  assert.ok(sealBtn, "seal button rendered for operator");
  await sealBtn.click();
  await new Promise(resolve => setTimeout(resolve, 0));
  await new Promise(resolve => setTimeout(resolve, 0));
  const text = page.textContent;
  assert.match(text, /修复隔离单（封存快照）/);
  assert.match(text, /从双写区修复/);
  assert.match(text, /双写页达到持久线/);   // 判定依据
  assert.match(text, /同位置封存前出现不同字节/);
  assert.match(text, /GATE21 ok/);          // 修复页读取文本
});
