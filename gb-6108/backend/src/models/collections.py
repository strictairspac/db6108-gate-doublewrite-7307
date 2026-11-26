from sqlalchemy import JSON, Boolean, Column, ForeignKey, Integer, LargeBinary, String, Table, UniqueConstraint
from .base import metadata


#: 一次掉电巡检的采集批次：采集单 + 送达副本 + 封存快照。
collections = Table(
    "collections", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("code", String(48), unique=True, nullable=False),
    Column("case_id", ForeignKey("cases.id"), nullable=False, index=True),
    Column("status", String(16), nullable=False, index=True),  # open / sealed
    Column("parameter", Integer, nullable=False),
    Column("actor", String(48), nullable=False),
    Column("manifest", JSON, nullable=False),
    Column("snapshot", JSON(none_as_null=True), nullable=True),
    Column("created_at", Integer, nullable=False),
    Column("sealed_at", Integer, nullable=True),
    Column("sealed_by", String(48), nullable=True),
)


#: 采集单上的每个页槽；空槽、待补、冲突都挂在这里。
collection_slots = Table(
    "collection_slots", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("collection_id", ForeignKey("collections.id"), nullable=False, index=True),
    Column("page", String(32), nullable=False),
    Column("durable_generation", Integer, nullable=False),
    Column("original_checksum", String(64), nullable=False),
    Column("conflict", Boolean, nullable=False, default=False),
    Column("conflict_reason", String(320), nullable=True),
    UniqueConstraint("collection_id", "page", name="uq_collection_page"),
)


#: 已收妥的副本/空槽记录。(slot, area) 唯一保证一个位置只有一份入库证据；
#: (slot, fingerprint) 唯一让同字节重试在数据库层就无法重复入库。
collection_copies = Table(
    "collection_copies", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("slot_id", ForeignKey("collection_slots.id"), nullable=False, index=True),
    Column("area", String(8), nullable=False),
    Column("generation", Integer, nullable=False),
    Column("checksum", String(64), nullable=False),
    Column("data", LargeBinary, nullable=False),
    Column("fingerprint", String(64), nullable=False),
    Column("is_empty", Boolean, nullable=False, default=False),
    Column("valid_checksum", Boolean, nullable=False, default=True),
    Column("actor", String(48), nullable=False),
    Column("received_at", Integer, nullable=False),
    UniqueConstraint("slot_id", "area", name="uq_slot_area"),
    UniqueConstraint("slot_id", "fingerprint", name="uq_slot_fingerprint"),
)
