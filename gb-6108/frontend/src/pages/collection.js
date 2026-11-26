import { api } from "../api/workbench.js";
import { errorText } from "../components/common/fields.js";
import { empty, pageHeading, section } from "../components/common/panel.js";
import { manifestTable, snapshotTable } from "../components/common/verdict.js";
import { el } from "../utils/dom.js";
import { cell, download, time } from "../utils/format.js";

const AREA_LABEL = {target: "目标区", shadow: "双写区"};
const OUTCOME_CLASS = {
  accepted: "state-done", damaged: "state-failed",
  duplicate: "state-pending", conflict: "state-failed",
};

function logLine(entry) {
  return el("li", {class: `log-line ${OUTCOME_CLASS[entry.outcome] || ""}`},
    el("code", {}, `${time(entry.at)} ${entry.page} · ${AREA_LABEL[entry.area] || entry.area}`),
    el("span", {}, entry.message));
}

export async function collectionPage(config, user, route) {
  const isOperator = user.role === "operator";
  const [cases, listed] = await Promise.all([api.cases(), api.collections()]);
  const selectedCase = cases.find(item => item.id === route.caseId) ?? cases.at(-1);
  let current = route.id ? await api.collection(route.id)
    : listed.length ? await api.collection(listed[0].id) : null;

  const feedback = errorText();
  const activity = el("ul", {class: "delivery-log", "aria-live": "polite"});
  const log = entry => activity.prepend(logLine(entry));
  const root = el("div", {class: "page collection-page"});
  let busy = false;

  const addLog = (page, area, outcome, message) =>
    log({at: Math.floor(Date.now() / 1000), page, area, outcome, message});

  async function refresh() {
    if (current) current = await api.collection(current.collection.id);
    render();
  }

  async function openCollection() {
    feedback.textContent = "";
    try {
      const created = await api.createCollection(selectedCase.id, {parameter: config.default_parameter});
      location.hash = `collection/${created.id}`;
    } catch (error) {
      feedback.textContent = error.message;
    }
  }

  // 乱序送达：严格按后端给的脚本顺序；每份正常副本额外重发一次，验证中断重试不重复入库。
  async function runDelivery() {
    if (busy || !current) return;
    busy = true;
    render();
    try {
      const {deliveries} = await api.deliveryScript(current.collection.id);
      for (const delivery of deliveries) {
        const payload = delivery.empty
          ? {page: delivery.page, area: delivery.area, generation: 0, checksum: "", data_hex: "", empty: true}
          : {page: delivery.page, area: delivery.area, generation: delivery.generation,
            checksum: delivery.checksum, data_hex: delivery.data_hex, empty: false};
        const result = await api.deliver(current.collection.id, payload);
        addLog(delivery.page, delivery.area, result.outcome, result.message);
        if (result.outcome === "accepted") {
          const retry = await api.deliver(current.collection.id, payload);
          addLog(delivery.page, delivery.area, retry.outcome, `中断重试：${retry.message}`);
        }
        await new Promise(resolve => setTimeout(resolve, 80));
      }
    } catch (error) {
      feedback.textContent = error.message;
    } finally {
      busy = false;
      await refresh();
    }
  }

  async function deliverOne(form) {
    const values = new FormData(form);
    const payload = {
      page: values.get("page").trim(), area: values.get("area"),
      generation: Number(values.get("generation")), checksum: values.get("checksum").trim(),
      data_hex: values.get("data_hex").trim(), empty: values.get("empty") === "on",
    };
    try {
      const result = await api.deliver(current.collection.id, payload);
      addLog(payload.page, payload.area, result.outcome, result.message);
      form.reset();
      await refresh();
    } catch (error) {
      feedback.textContent = error.message;
    }
  }

  async function seal() {
    feedback.textContent = "";
    try {
      await api.seal(current.collection.id);
      await refresh();
    } catch (error) {
      feedback.textContent = error.message;
    }
  }

  async function exportSnapshot() {
    feedback.textContent = "";
    try {
      await download(await api.exportCollection(current.collection.id),
        `collection-${current.collection.id}.json`);
    } catch (error) {
      feedback.textContent = error.message;
    }
  }

  function casePicker() {
    return el("label", {class: "field"}, "业务资料",
      el("select", {onchange: event => { location.hash = `collection/case/${event.target.value}`; }},
        cases.map(item => el("option", {value: item.id,
          selected: selectedCase && item.id === selectedCase.id}, `${item.code} ${item.title}`))));
  }

  function manualForm() {
    const form = el("form", {class: "manual-delivery"},
      el("div", {class: "form-grid"},
        el("label", {}, "页号", el("input", {name: "page", required: true, maxlength: 32, placeholder: "N1-021"})),
        el("label", {}, "位置", el("select", {name: "area"},
          el("option", {value: "target"}, "目标区"), el("option", {value: "shadow"}, "双写区"))),
        el("label", {}, "代次", el("input", {name: "generation", type: "number", min: 0, value: 1})),
        el("label", {}, "SHA-256 原校验值", el("input", {name: "checksum", maxlength: 64, placeholder: "64 位十六进制"})),
        el("label", {class: "wide"}, "副本字节（十六进制）", el("input", {name: "data_hex", placeholder: "例如 47415445"})),
        el("label", {class: "check-line"}, el("input", {name: "empty", type: "checkbox"}), "空槽采集记录")),
      el("button", {type: "submit"}, "补送 / 登记"), feedback);
    form.addEventListener("submit", event => { event.preventDefault(); deliverOne(form); });
    return form;
  }

  function render() {
    const collection = current?.collection;
    const sealed = collection?.status === "sealed";
    const actions = el("div", {class: "heading-actions"},
      isOperator && selectedCase && !current ? el("button", {type: "button", onclick: openCollection}, "建立采集单") : null,
      current && !sealed && isOperator
        ? el("button", {type: "button", disabled: busy, onclick: runDelivery}, busy ? "送达中…" : "乱序送达全部副本")
        : null,
      current && !sealed && isOperator ? el("button", {type: "button", disabled: busy, onclick: seal}, "封存证据") : null,
      sealed ? el("button", {type: "button", onclick: exportSnapshot}, "导出封存证据") : null);

    const nodes = [
      pageHeading(config.modules[2],
        "掉电后目标区与双写区原始页乱序送达，按现场采集单核对页号、持久代与原校验值", actions),
      feedback,
      section("现场采集单", casePicker(),
        current ? manifestTable(current.progress, current.preview)
          : empty("选择资料并建立采集单后，空槽、待补与冲突都会在这里逐页留痕。")),
    ];
    if (current && !sealed && isOperator) nodes.push(section("手动补送 / 空槽登记", manualForm()));
    if (activity.childNodes.length) nodes.push(section("送达与判定流水", activity));
    if (sealed) {
      const snapshot = collection.snapshot;
      nodes.push(el("section", {class: "panel sealed-panel"},
        el("h2", {}, "修复隔离单（封存快照）"),
        el("p", {class: "seal-meta"}, `封存人 ${snapshot.sealed_by} · ${time(snapshot.sealed_at)} · ${snapshot.summary}`),
        el("dl", {class: "metrics"}, Object.entries(snapshot.metrics).map(([label, value]) =>
          el("div", {}, el("dt", {}, label), el("dd", {}, cell(value))))),
        snapshotTable(snapshot)));
    }
    root.replaceChildren(...nodes);
  }

  render();
  return root;
}
