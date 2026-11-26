"""采集批次的持久化服务：乱序接收、幂等入库、冲突隔离与封存。

并发口径：
* 补送与封存都在一个数据库事务内先锁定 ``collections`` 行（FOR UPDATE），
  二者串行化。封存只纳入提交时已经收妥的副本；封存提交后到达的补送会因
  状态已变为 sealed 被拒绝，从而做到「证据以封存那刻已收妥的副本为准」。
* 同一位置重复送达由 ``uq_slot_area`` 唯一约束兜底，同字节重试由
  ``uq_slot_fingerprint`` 唯一约束兜底，二者都不会产生重复入库。
"""

from time import time
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import insert, select, update
from sqlalchemy.exc import IntegrityError

from src.constants.collection_state import CollectionState
from src.domain.collection import (
    Delivery,
    copy_fingerprint,
    intake as build_intake,
    judge_slot,
    manifest_views,
    seal_snapshot,
)
from src.domain.collection.delivery import (
    ManifestEntry,
    ReceivedCopy,
    Slot,
)
from src.domain.image import digest
from src.models.cases import cases
from src.models.collections import collection_copies, collection_slots, collections
from . import audit


def get(db, collection_id):
    row = db.execute(
        select(collections, cases.c.title.label("case_title"))
        .join(cases, cases.c.id == collections.c.case_id)
        .where(collections.c.id == collection_id)
    ).mappings().first()
    if row is None:
        raise HTTPException(404, "采集批次不存在")
    return dict(row)


def list_entries(db):
    rows = db.execute(
        select(collections, cases.c.title.label("case_title"))
        .join(cases, cases.c.id == collections.c.case_id)
        .order_by(collections.c.id.desc()).limit(100)
    ).mappings()
    return [dict(row) for row in rows]


def create(db, case_id, parameter, actor):
    case = db.execute(select(cases).where(cases.c.id == case_id)).mappings().first()
    if case is None:
        raise HTTPException(404, "资料不存在")
    bundle = build_intake(case["payload"], parameter)
    now = int(time())
    code = f"COL-{uuid4().hex[:12].upper()}"
    result = db.execute(insert(collections).values(
        code=code, case_id=case_id, status=CollectionState.OPEN, parameter=parameter,
        actor=actor, manifest=bundle["manifest"], created_at=now,
    ))
    collection_id = result.inserted_primary_key[0]
    for entry in bundle["manifest"]:
        db.execute(insert(collection_slots).values(
            collection_id=collection_id, page=entry["page"],
            durable_generation=entry["durable_generation"],
            original_checksum=entry["original_checksum"], conflict=False,
        ))
    audit.record(db, "create_collection", actor, "collection", collection_id)
    return get(db, collection_id), bundle["deliveries"]


def _locked_collection(db, collection_id):
    """锁定采集批次行，串行化补送与封存。"""
    row = db.execute(
        select(collections).where(collections.c.id == collection_id).with_for_update()
    ).mappings().first()
    if row is None:
        raise HTTPException(404, "采集批次不存在")
    return dict(row)


def _load_slots(db, collection_id):
    slot_rows = db.execute(
        select(collection_slots).where(collection_slots.c.collection_id == collection_id)
        .order_by(collection_slots.c.id)
    ).mappings().all()
    copy_rows = db.execute(
        select(collection_copies, collection_slots.c.collection_id)
        .join(collection_slots, collection_slots.c.id == collection_copies.c.slot_id)
        .where(collection_slots.c.collection_id == collection_id)
    ).mappings().all()

    slots = {}
    for row in slot_rows:
        entry = ManifestEntry(row["page"], row["durable_generation"], row["original_checksum"])
        slots[row["id"]] = Slot(entry=entry, conflict=bool(row["conflict"]),
                                conflict_reason=row["conflict_reason"])
    for row in copy_rows:
        slot = slots[row["slot_id"]]
        if row["is_empty"]:
            slot.empty_areas.add(row["area"])
        else:
            slot.copies[row["area"]] = ReceivedCopy(
                area=row["area"], generation=row["generation"], checksum=row["checksum"],
                data=bytes(row["data"]), valid=bool(row["valid_checksum"]),
                received_at=row["received_at"], fingerprint=row["fingerprint"],
            )
    return slots, slot_rows


def _slot_by_page(db, collection_id, page):
    row = db.execute(
        select(collection_slots).where(
            collection_slots.c.collection_id == collection_id,
            collection_slots.c.page == page,
        ).with_for_update()
    ).mappings().first()
    if row is None:
        raise HTTPException(404, f"采集单中没有页 {page}")
    return dict(row)


def deliver(db, collection_id, form, actor):
    collection = _locked_collection(db, collection_id)
    if collection["status"] != CollectionState.OPEN:
        raise HTTPException(409, "采集批次已封存，补送副本不再纳入证据")
    slot_row = _slot_by_page(db, collection_id, form.page)
    now = int(time())

    if form.empty:
        return _deliver_empty(db, slot_row, form, actor, now)

    try:
        delivery = Delivery(
            page=form.page, area=form.area, generation=form.generation,
            checksum=form.checksum, data=bytes.fromhex(form.data_hex), label="补送副本",
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    expected = digest(delivery.page, delivery.generation, delivery.data)
    valid = expected == delivery.checksum
    fingerprint = copy_fingerprint(
        delivery.area, delivery.generation, delivery.checksum, delivery.data
    )

    existing = db.execute(
        select(collection_copies).where(
            collection_copies.c.slot_id == slot_row["id"],
            collection_copies.c.area == delivery.area,
        )
    ).mappings().first()
    if existing is not None:
        if existing["fingerprint"] == fingerprint:
            return {"outcome": "duplicate",
                    "message": "同一份副本重试，已按幂等规则忽略，未重复入库"}
        if bytes(existing["data"]) != delivery.data:
            reason = (
                f"{delivery.area} 位置封存前收到不同字节"
                f"（原 {existing['checksum'][:12]}… / 新 {delivery.checksum[:12]}…），该页隔离"
            )
            db.execute(update(collection_slots).where(collection_slots.c.id == slot_row["id"])
                       .values(conflict=True, conflict_reason=reason))
            audit.record(db, "isolate_page", actor, "slot", slot_row["id"])
            return {"outcome": "conflict", "message": reason}
        raise HTTPException(409, "该位置已收过相同字节，但代次或校验值不一致，本次送达已拒绝")

    try:
        db.execute(insert(collection_copies).values(
            slot_id=slot_row["id"], area=delivery.area, generation=delivery.generation,
            checksum=delivery.checksum, data=delivery.data, fingerprint=fingerprint,
            is_empty=False, valid_checksum=valid, actor=actor, received_at=now,
        ))
    except IntegrityError as exc:
        # 并发下唯一约束兜底：同位置或同指纹已由其它事务入库。
        raise HTTPException(409, "该位置副本已入库，重复送达已拒绝") from exc

    audit.record(db, "deliver_copy", actor, "slot", slot_row["id"])
    outcome = "accepted" if valid else "damaged"
    message = "副本收妥，校验通过" if valid else "副本已入库，但重算校验不一致，标记为损坏"
    return {"outcome": outcome, "message": message, "fingerprint": fingerprint}


def _deliver_empty(db, slot_row, form, actor, now):
    existing = db.execute(
        select(collection_copies).where(
            collection_copies.c.slot_id == slot_row["id"],
            collection_copies.c.area == form.area,
        )
    ).mappings().first()
    if existing is not None:
        if existing["is_empty"]:
            return {"outcome": "duplicate", "message": "空槽登记已存在，重复提交已忽略"}
        raise HTTPException(409, "该位置已有副本，不能登记为空槽")
    fingerprint = copy_fingerprint(form.area, 0, "", b"")
    try:
        db.execute(insert(collection_copies).values(
            slot_id=slot_row["id"], area=form.area, generation=0, checksum="",
            data=b"", fingerprint=fingerprint, is_empty=True, valid_checksum=True,
            actor=actor, received_at=now,
        ))
    except IntegrityError as exc:
        raise HTTPException(409, "该位置采集记录已存在，重复登记已拒绝") from exc
    audit.record(db, "register_empty", actor, "slot", slot_row["id"])
    return {"outcome": "accepted", "message": f"已登记 {form.area} 空槽采集记录",
            "fingerprint": fingerprint}


def seal(db, collection_id, actor):
    collection = _locked_collection(db, collection_id)
    if collection["status"] == CollectionState.SEALED:
        raise HTTPException(409, "采集批次已经封存，证据不可变")
    slots, slot_rows = _load_slots(db, collection_id)
    ordered = [slots[row["id"]] for row in slot_rows]
    now = int(time())
    snapshot = seal_snapshot(ordered, sealed_at=now, sealed_by=actor)
    # 落库前把冲突页状态同步回 slot 表（封存判定不会引入新冲突，这里只做一致性保证）。
    for slot_id, slot in slots.items():
        if slot.conflict:
            db.execute(update(collection_slots).where(collection_slots.c.id == slot_id)
                       .values(conflict=True, conflict_reason=slot.conflict_reason))
    db.execute(update(collections).where(collections.c.id == collection_id).values(
        status=CollectionState.SEALED, snapshot=snapshot, sealed_at=now, sealed_by=actor,
    ))
    audit.record(db, "seal_collection", actor, "collection", collection_id)
    return get(db, collection_id)


def delivery_script(db, collection_id):
    """返回该采集批次剩余应送达的副本脚本（乱序，含空槽登记）。

    已收妥/已登记的位置不再出现，前端可反复拉取驱动补送。
    """
    collection = get(db, collection_id)
    if collection["status"] != CollectionState.OPEN:
        return []
    slots, slot_rows = _load_slots(db, collection_id)
    bundle = build_intake(_case_payload(db, collection["case_id"]), collection["parameter"])
    script = []
    for delivery in bundle["deliveries"]:
        slot = next((s for s in slots.values() if s.page == delivery["page"]), None)
        if slot is None:
            continue
        if delivery["area"] in slot.copies or delivery["area"] in slot.empty_areas:
            continue
        script.append(delivery)
    return script


def _case_payload(db, case_id):
    return db.execute(select(cases.c.payload).where(cases.c.id == case_id)).scalar()


def detail(db, collection_id):
    collection = get(db, collection_id)
    slots, slot_rows = _load_slots(db, collection_id)
    ordered = [slots[row["id"]] for row in slot_rows]
    progress = manifest_views(ordered)
    # 每个页槽的即时判定：收齐的页可先判，没到的显示待补。
    preview = []
    for slot in ordered:
        judgement = judge_slot(slot)
        preview.append({"页号": slot.page, "即时判定": judgement.decision.value,
                        "判定依据": "；".join(judgement.reasons)})
    return {
        "collection": collection,
        "progress": progress,
        "preview": preview,
        "pending_deliveries": _pending(ordered),
    }


def _pending(slots):
    """还缺哪些送达动作，供前端「补送」按钮逐条驱动。"""
    pending = []
    for slot in slots:
        for area in ("target", "shadow"):
            if area not in slot.copies and area not in slot.empty_areas:
                pending.append({"page": slot.page, "area": area})
    return pending
