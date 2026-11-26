// 修复隔离单页渲染：封存采集单逐页判定 + 执行批次复核。
// 运行：node tests/evidence_page.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

class FakeNode {
  constructor(tag) {
    this.tag = tag; this.attrs = {}; this.children = []; this.listeners = {};
    this.style = {}; this.disabled = false; this._text = "";
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); }
  append(...kids) { for (const k of kids.flat(Infinity)) if (k != null && k !== false) this.children.push(k); }
  replaceChildren(...kids) { this.children = kids.flat(Infinity).filter(Boolean); }
  querySelector(sel) {
    const want = sel.slice(1);
    return walk(this).find(n => n.attrs.id === want ||
      (n.attrs.class || "").split(" ").includes(want)) || null;
  }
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
}
function walk(node, acc = []) {
  if (!(node instanceof FakeNode)) return acc;
  acc.push(node);
  node.children.forEach(c => walk(c, acc));
  return acc;
}
globalThis.Node = FakeNode;
globalThis.document = {createElement: tag => new FakeNode(tag), querySelector: () => null};
globalThis.location = {hash: "#evidence"};
globalThis.sessionStorage = {getItem: () => null, setItem() {}, removeItem() {}};

const sealedSnapshot = {
  sealed_at: 1700, sealed_by: "operator",
  summary: "封存 2 页：修复 1 页，原页通过 0 页，隔离 1 页，待补 0 页。",
  metrics: {"已修复": 1, "原页通过": 0, "隔离页": 1, "待补页": 0},
  rows: [
    {"页号": "N1-021", "持久代": 8, "原校验值": "a".repeat(64),
      "目标区": {代次: 8, 校验: "损坏"}, "双写区": {代次: 8, 校验: "通过"},
      "判定": "从双写区修复", "判定依据": "双写页校验通过，且代次达到持久线", "读取文本": "GATE21 ok"},
    {"页号": "N1-023", "持久代": 6, "原校验值": "b".repeat(64),
      "目标区": "待补", "双写区": "待补", "判定": "隔离",
      "判定依据": "已知持久代无可用副本", "读取文本": null},
  ],
};

globalThis.fetch = async url => {
  const path = url.replace("/api", "");
  let body = {};
  if (path === "/runs") body = [{id: 5, case_title: "北一闸", status: "done",
    result: {summary: "核查 5 页", metrics: {"已修复": 2, "隔离页": 1, "原页通过": 2},
      rows: [{"页号": "N1-021", "结论": "从双写区修复"}]}, digest: "abc123"}];
  else if (path === "/collections") body = [{id: 3, code: "COL-3", case_title: "北一闸", status: "sealed", snapshot: sealedSnapshot}];
  else if (path === "/runs/5/review") body = null;
  else body = {};
  return {ok: true, json: async () => body, blob: async () => ({})};
};

const config = {title: "t", modules: ["启闭值守", "故障页清单", "采集封存", "双写复核", "修复隔离单"]};
const { evidencePage } = await import("../src/pages/evidence.js");

test("evidence page shows sealed sheet with per-page verdict and basis", async () => {
  const page = await evidencePage(config, {role: "viewer"}, {id: null});
  const text = page.textContent;
  assert.match(text, /修复隔离单 · 采集封存/);
  assert.match(text, /从双写区修复/);
  assert.match(text, /双写页校验通过，且代次达到持久线/);
  assert.match(text, /已知持久代无可用副本/);
  assert.match(text, /GATE21 ok/);
});

test("evidence page keeps the run review section and its summary", async () => {
  const reviewer = await evidencePage(config, {role: "reviewer"}, {id: null});
  const text = reviewer.textContent;
  assert.match(text, /双写复核（执行批次）/);
  assert.match(text, /核查 5 页/);
  assert.match(text, /签署复核/);  // 复核员看到签署表单
  // 观察员不签核，只看到待签提示
  const viewerPage = await evidencePage(config, {role: "viewer"}, {id: null});
  assert.match(viewerPage.textContent, /待复核员签署/);
});
