import { table } from "./table.js";
import { cell } from "../../utils/format.js";
import { el } from "../../utils/dom.js";

/** 现场采集单进度表：空槽、待补、冲突逐页留痕。 */
export function manifestTable(progress, preview) {
  const verdictByPage = Object.fromEntries((preview || []).map(item => [item["页号"], item]));
  return table(
    ["页号", "持久代", "采集状态", "目标区", "双写区", "即时判定", "冲突说明"],
    progress.map(row => {
      const verdict = verdictByPage[row["页号"]];
      return [
        row["页号"], row["持久代"],
        el("span", {class: `state-tag state-${row["采集状态"]}`}, row["采集状态"]),
        row["目标区"], row["双写区"],
        verdict ? el("span", {title: verdict["判定依据"]}, verdict["即时判定"]) : "—",
        row["冲突说明"] || "—",
      ];
    }),
    "现场采集单",
  );
}

/** 封存快照逐页判定表：每页都给判定结论与判定依据。 */
export function snapshotTable(snapshot) {
  const areaCell = value =>
    typeof value === "object" ? `${value["校验"]}·第${value["代次"]}代` : cell(value);
  return table(
    ["页号", "持久代", "原校验值", "目标区", "双写区", "判定", "判定依据", "读取文本"],
    snapshot.rows.map(row => [
      row["页号"], row["持久代"],
      el("code", {}, `${row["原校验值"].slice(0, 16)}…`),
      areaCell(row["目标区"]), areaCell(row["双写区"]),
      el("strong", {class: `verdict verdict-${row["判定"]}`}, row["判定"]),
      row["判定依据"], row["读取文本"] ?? "—",
    ]),
    "封存快照逐页判定",
  );
}
