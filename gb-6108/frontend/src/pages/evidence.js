import { api } from "../api/workbench.js";
import { errorText, field } from "../components/common/fields.js";
import { empty, pageHeading, section } from "../components/common/panel.js";
import { resultTable } from "../components/common/table.js";
import { snapshotTable } from "../components/common/verdict.js";
import { submit } from "../hooks/submit.js";
import { el } from "../utils/dom.js";
import { cell, download, time } from "../utils/format.js";

function reviewForm(id, saved) {
  const form = el("form", {id: "review-form"},
    field("复核意见", el("textarea", {name: "note", required: true, minlength: 3, maxlength: 500, rows: 3})),
    errorText(), el("button", {type: "submit"}, "签署复核"));
  submit(form, async values => saved(await api.submitReview(id, {note: values.get("note")})));
  return form;
}

function signature(review) {
  return el("div", {"data-testid": "reviewed", class: "signature"},
    el("strong", {}, `已签署 · ${review.actor}`), el("p", {}, review.note), el("time", {}, time(review.created_at)));
}

function sealedPanel(sealed, user, issue) {
  if (!sealed.length) return empty("还没有封存的采集批次；在「采集封存」页封存后，逐页判定与依据会出现在这里。");
  const current = sealed[0];
  const snapshot = current.snapshot;
  const exportButton = el("button", {type: "button", onclick: async () => {
    exportButton.disabled = true;
    try {
      await download(await api.exportCollection(current.id), `collection-${current.id}.json`);
    } catch (error) {
      issue.textContent = error.message;
    } finally {
      exportButton.disabled = false;
    }
  }}, "导出封存证据");
  return el("div", {class: "stack"},
    el("p", {class: "seal-meta"},
      `${current.code} · 封存人 ${snapshot.sealed_by} · ${time(snapshot.sealed_at)} · ${snapshot.summary}`),
    el("dl", {class: "metrics"}, Object.entries(snapshot.metrics).map(([label, value]) =>
      el("div", {}, el("dt", {}, label), el("dd", {}, cell(value))))),
    user.role === "operator" ? exportButton : null,
    snapshotTable(snapshot));
}

export async function evidencePage(config, user, route) {
  const issue = errorText();
  const [runs, collections] = await Promise.all([api.runs(), api.collections()]);
  const sealed = collections.filter(item => item.status === "sealed");
  const run = route.id ? runs.find(item => item.id === route.id) ?? runs[0] : runs[0];

  const nodes = [
    pageHeading(config.modules[4], "每页给出判定结论与依据，封存快照不可变。"),
    issue,
    section("修复隔离单 · 采集封存", sealedPanel(sealed, user, issue)),
  ];

  if (run?.result) {
    const review = await api.review(run.id);
    const exportButton = el("button", {type: "button", onclick: async () => {
      exportButton.disabled = true;
      issue.textContent = "";
      try {
        await download(await api.export(run.id), `evidence-${run.id}.json`);
      } catch (error) {
        issue.textContent = error.message;
      } finally {
        exportButton.disabled = false;
      }
    }}, "导出证据");
    const signing = el("div", {});
    signing.append(review ? signature(review) : user.role === "reviewer" ?
      reviewForm(run.id, data => signing.replaceChildren(signature(data))) : empty("待复核员签署。"));
    const options = el("select", {"aria-label": "选择已完成的批次", onchange: event => {
      location.hash = `evidence/${event.target.value}`;
    }}, runs.filter(item => item.status === "done")
      .map(item => el("option", {value: item.id, selected: item.id === run.id}, `#${item.id} ${item.case_title}`)));
    nodes.push(el("section", {class: "panel"},
      el("h2", {}, "双写复核（执行批次）"), options,
      el("div", {class: "feature evidence-summary"},
        el("div", {}, el("h3", {}, "批次判定"), el("p", {}, run.result.summary)),
        el("details", {}, el("summary", {}, "证据摘要"), el("code", {}, run.digest))),
      el("dl", {class: "metrics"}, Object.entries(run.result.metrics).map(([label, value]) =>
        el("div", {}, el("dt", {}, label), el("dd", {}, cell(value))))),
      el("h3", {}, "业务结果明细"),
      run.result.rows.length ? resultTable(run.result.rows) : empty("此批次无明细。"),
      el("h3", {}, "复核签署"), signing, exportButton));
  }
  return el("div", {class: "page evidence"}, ...nodes);
}
