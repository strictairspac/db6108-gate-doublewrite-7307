"""采集单、副本接收、逐页判定与封存快照。

数据结构全部使用不可变 dataclass / 基础类型，状态演进通过返回新对象完成，
方便把同一套规则同时用于内存单测和数据库持久化的服务层。
"""

from dataclasses import dataclass, field
from enum import StrEnum

from ..image import digest


class HTTPConflict(Exception):
    """服务层把它映射成 409，领域层不依赖 Web 框架。"""


#: 两个送达位置：目标区（数据页）与双写区（影子页）。
COPY_AREAS = ("target", "shadow")


class SlotState(StrEnum):
    """采集单中每个页槽的采集进度。"""

    PENDING = "待补"
    PARTIAL = "待补"      # 只到了一侧副本，另一侧仍需补送
    READY = "可判定"      # 两侧均已收妥（含空槽登记），可先行判定
    CONFLICT = "已隔离"   # 封存前同位置出现不同字节，整页隔离


class SlotDecision(StrEnum):
    """封存快照中每页的最终判定。"""

    KEEP = "保留数据页"
    REPAIR = "从双写区修复"
    ISOLATE = "隔离"
    PENDING = "待补"


#: 判定结论对应的汇总指标键，与 scenario.CONFIG 的 facts 保持一致。
SEAL_DECISIONS = {
    SlotDecision.KEEP: "原页通过",
    SlotDecision.REPAIR: "已修复",
    SlotDecision.ISOLATE: "隔离页",
    SlotDecision.PENDING: "待补页",
}


@dataclass(frozen=True)
class ManifestEntry:
    """现场采集单的一行：页号、可信持久代与原始校验值。"""

    page: str
    durable_generation: int
    original_checksum: str


@dataclass(frozen=True)
class ReceivedCopy:
    """一份已收妥的副本及其核验结果。"""

    area: str
    generation: int
    checksum: str
    data: bytes
    valid: bool
    received_at: int
    fingerprint: str


@dataclass
class Slot:
    """采集过程中一个页槽的可变工作状态。"""

    entry: ManifestEntry
    copies: dict[str, ReceivedCopy] = field(default_factory=dict)
    empty_areas: set[str] = field(default_factory=set)
    conflict: bool = False
    conflict_reason: str | None = None

    @property
    def page(self):
        return self.entry.page

    def state(self):
        if self.conflict:
            return SlotState.CONFLICT
        if self._covered() == COPY_AREAS:
            return SlotState.READY
        return SlotState.PARTIAL if self.copies or self.empty_areas else SlotState.PENDING

    def _covered(self):
        return tuple(area for area in COPY_AREAS if area in self.copies or area in self.empty_areas)


def copy_fingerprint(area, generation, checksum, data):
    """同一份副本的重试指纹：位置 + 代次 + 校验值 + 字节内容。

    中断后重发完全相同的副本时指纹一致，服务层据此跳过重复入库。
    """
    material = "\x1f".join([area, str(generation), checksum, data.hex()])
    return digest("fingerprint", 0, material.encode())


def build_manifest(images):
    """从故障注入产物生成现场采集单。

    :param images: 每项为 ``(page, durable_generation, target, shadow_or_none)``，
        其中 target/shadow 为 :class:`~src.domain.image.Image` 或 ``None``（空槽）。
    """
    entries = []
    for page, durable, target, shadow in images:
        reference = target if target is not None else shadow
        if reference is None:
            raise ValueError(f"页 {page} 的目标区与双写区均缺失，无法登记原校验值")
        entries.append(ManifestEntry(page, durable, reference.checksum))
    return entries


def _check_copy(page, area, generation, data, checksum):
    if area not in COPY_AREAS:
        raise ValueError("送达位置只能是 target 或 shadow")
    if type(generation) is not int or generation < 0:
        raise ValueError("代次需为非负整数")
    if not isinstance(data, bytes) or not data:
        raise ValueError("副本字节不能为空，空槽请单独登记")
    expected = digest(page, generation, data)
    valid = expected == checksum
    return expected, valid


def receive_copy(slot, area, generation, checksum, data, received_at):
    """把一份副本收入页槽，返回 ``(状态, 说明)``。

    * 指纹相同（同字节同代次同校验同位置）视为中断重试，幂等忽略，不重复入库。
    * 同位置已收过且字节不同：封存前冲突，整页隔离。
    * 字节相同但代次/校验值不一致：拒绝本次送达，不改变既有证据，也不隔离。
    * 校验值与按页号/代次/字节重算的 SHA-256 不一致时允许入库但标记损坏，
      判定阶段不会采用损坏副本。
    """
    page = slot.page
    if area in slot.empty_areas:
        raise HTTPConflict(f"页 {page} 的 {area} 已登记空槽采集记录，不能再收入副本")
    expected, valid = _check_copy(page, area, generation, data, checksum)
    fingerprint = copy_fingerprint(area, generation, checksum, data)
    existing = slot.copies.get(area)
    if existing is not None:
        if existing.fingerprint == fingerprint:
            return "duplicate", "同一份副本重试，已按幂等规则忽略，未重复入库"
        if existing.data != data:
            slot.conflict = True
            slot.conflict_reason = (
                f"{area} 位置封存前收到不同字节"
                f"（原 {existing.checksum[:12]}… / 新 {checksum[:12]}…），该页隔离"
            )
            return "conflict", slot.conflict_reason
        raise HTTPConflict(
            f"页 {page} 的 {area} 已收过相同字节，但代次或校验值不一致，本次送达已拒绝"
        )
    slot.copies[area] = ReceivedCopy(
        area=area, generation=generation, checksum=checksum, data=bytes(data),
        valid=valid, received_at=received_at, fingerprint=fingerprint,
    )
    if not valid:
        return "damaged", "副本已入库，但页号/代次/字节重算校验不一致，标记为损坏"
    return "accepted", "副本收妥，校验通过"


def register_empty(slot, area, received_at):
    """登记空槽采集记录：空槽也必须留痕，不能当成「没送到」。"""
    if area not in COPY_AREAS:
        raise ValueError("送达位置只能是 target 或 shadow")
    if area in slot.copies:
        raise HTTPConflict(f"页 {slot.page} 的 {area} 已有副本，不能登记为空槽")
    if area in slot.empty_areas:
        return "duplicate", "空槽登记已存在，重复提交已忽略"
    slot.empty_areas.add(area)
    return "accepted", f"已登记 {area} 空槽采集记录"


def _usable(slot, area):
    copy = slot.copies.get(area)
    if copy is None or not copy.valid:
        return None
    if copy.generation != slot.entry.durable_generation:
        return None
    return copy


def judge_slot(slot):
    """收齐后（或封存时）对单页做判定，返回 :class:`SlotJudgement`。

    判定依据全部保留在 ``reasons`` 里，供修复隔离单逐页展示。
    """
    entry = slot.entry
    reasons = []
    target = slot.copies.get("target")
    shadow = slot.copies.get("shadow")

    if slot.conflict:
        reasons.append(slot.conflict_reason or "同位置封存前出现不同字节")
        return SlotJudgement(slot, SlotDecision.ISOLATE, None, reasons)

    for area, copy in slot.copies.items():
        if not copy.valid:
            reasons.append(f"{area} 副本校验损坏，不参与持久代选择")
        elif copy.generation != entry.durable_generation:
            reasons.append(
                f"{area} 为第 {copy.generation} 代，低于可信持久代 {entry.durable_generation}，拒绝退代"
            )

    target_ok = _usable(slot, "target")
    shadow_ok = _usable(slot, "shadow")

    missing = [area for area in COPY_AREAS
               if area not in slot.copies and area not in slot.empty_areas]
    if missing:
        reasons.append(f"{'、'.join(missing)} 副本未到，显示待补，暂不出最终结论")
        return SlotJudgement(slot, SlotDecision.PENDING, None, reasons)

    if target_ok and shadow_ok and target_ok.checksum != shadow_ok.checksum:
        reasons.append("目标区与双写区同代校验各自通过，但字节内容冲突，不能按时间戳取舍")
        return SlotJudgement(slot, SlotDecision.ISOLATE, None, reasons)

    if target_ok:
        reasons.append("目标页校验通过且达到已知持久代，保留数据页")
        return SlotJudgement(slot, SlotDecision.KEEP, target_ok, reasons)
    if shadow_ok:
        reasons.append("目标页不可用，双写页校验通过且达到持久线，从双写区修复")
        return SlotJudgement(slot, SlotDecision.REPAIR, shadow_ok, reasons)

    if "target" in slot.empty_areas and "shadow" in slot.empty_areas:
        reasons.append("目标区与双写区均登记为空槽，持久代无任何副本")
    elif target is None and shadow is None:
        reasons.append("两侧均无有效副本")
    else:
        reasons.append("已知持久代没有可用副本")
    return SlotJudgement(slot, SlotDecision.ISOLATE, None, reasons)


@dataclass(frozen=True)
class SlotJudgement:
    slot: Slot
    decision: SlotDecision
    chosen: ReceivedCopy | None
    reasons: list[str]

    def as_row(self):
        entry = self.slot.entry
        target = self.slot.copies.get("target")
        shadow = self.slot.copies.get("shadow")

        def copy_view(copy, area):
            if copy is None:
                return "空槽" if area in self.slot.empty_areas else "待补"
            return {
                "代次": copy.generation,
                "校验": "通过" if copy.valid else "损坏",
                "字节数": len(copy.data),
                "送达时间": copy.received_at,
                "指纹": copy.fingerprint,
            }

        return {
            "页号": entry.page,
            "持久代": entry.durable_generation,
            "原校验值": entry.original_checksum,
            "目标区": copy_view(target, "target"),
            "双写区": copy_view(shadow, "shadow"),
            "判定": self.decision.value,
            "判定依据": "；".join(self.reasons),
            "读取文本": self.chosen.data.decode("utf-8", "replace") if self.chosen else None,
        }


def manifest_views(slots):
    """采集进度视图：每个页槽一行，空槽与待补都显式展示。"""
    rows = []
    for slot in slots:
        rows.append({
            "页号": slot.page,
            "持久代": slot.entry.durable_generation,
            "采集状态": slot.state().value,
            "目标区": _area_view(slot, "target"),
            "双写区": _area_view(slot, "shadow"),
            "冲突说明": slot.conflict_reason,
        })
    return rows


def _area_view(slot, area):
    if area in slot.empty_areas:
        return "空槽已登记"
    copy = slot.copies.get(area)
    if copy is None:
        return "待补"
    return f"第{copy.generation}代·{'校验通过' if copy.valid else '校验损坏'}"


def seal_snapshot(slots, sealed_at, sealed_by):
    """封存：以封存那一刻已收妥的副本为准，生成不可变证据快照。

    封存之后到达的补送副本不再影响本快照；并发补送由数据库行锁保证
    只有收妥并提交的副本才会出现在这里。
    """
    rows = []
    metrics = {label: 0 for label in SEAL_DECISIONS.values()}
    for slot in slots:
        judgement = judge_slot(slot)
        metrics[SEAL_DECISIONS[judgement.decision]] += 1
        rows.append(judgement.as_row())
    pending = metrics["待补页"]
    isolated = metrics["隔离页"]
    summary = (
        f"封存 {len(slots)} 页：修复 {metrics['已修复']} 页，"
        f"原页通过 {metrics['原页通过']} 页，隔离 {isolated} 页，待补 {pending} 页。"
    )
    return {
        "sealed_at": sealed_at,
        "sealed_by": sealed_by,
        "summary": summary,
        "metrics": metrics,
        "rows": rows,
    }
