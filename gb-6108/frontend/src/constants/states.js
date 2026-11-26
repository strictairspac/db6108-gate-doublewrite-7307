export const States = Object.freeze({
  queued: "等待执行", done: "已完成", failed: "执行失败",
  open: "采集中", sealed: "已封存",
});

export const Actions = Object.freeze({
  create_case: "登记资料", enqueue: "提交执行", done: "执行完成", failed: "执行失败", review: "复核签署",
  create_collection: "建立采集单", deliver_copy: "接收副本", register_empty: "登记空槽",
  isolate_page: "冲突隔离", seal_collection: "封存证据",
});
