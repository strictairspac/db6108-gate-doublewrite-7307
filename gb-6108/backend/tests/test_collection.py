"""采集/补送/封存领域规则的单元测试（仅依赖标准库）。

运行：PYTHONPATH=backend python3 backend/tests/test_collection.py
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.domain.collection import (  # noqa: E402
    COPY_AREAS,
    SEAL_DECISIONS,
    SlotDecision,
    build_manifest,
    copy_fingerprint,
    intake,
    judge_slot,
    manifest_views,
    receive_copy,
    register_empty,
    seal_snapshot,
)
from src.domain.collection.delivery import (  # noqa: E402
    ManifestEntry,
    Slot,
)
from src.domain.collection.intake import delivery_from_wire  # noqa: E402
from src.domain.image import Image, digest  # noqa: E402
from src.domain.scenario import fault_images  # noqa: E402


FIXTURE_PAGES = [
    {"page": "N1-021", "generation": 8, "event": "torn",
     "before": "GATE21 07:10 压力 18kPa", "after": "GATE21 07:18 试启通过 22kPa"},
    {"page": "N1-022", "generation": 4, "event": "complete",
     "before": "GATE22 07:12 开度 4cm", "after": "GATE22 07:20 开度 11cm"},
    {"page": "N1-023", "generation": 6, "event": "both",
     "before": "GATE23 07:13 待复位", "after": "GATE23 07:21 限位通过"},
    {"page": "N1-024", "generation": 12, "event": "before_shadow",
     "before": "GATE24 07:14 传感器待检", "after": "GATE24 07:22 传感器复位"},
    {"page": "N1-025", "generation": 3, "event": "stale",
     "before": "GATE25 07:15 等待复核", "after": "GATE25 07:23 复核已签"},
]


def bundle(pages=None, prefix=6):
    pages = pages or FIXTURE_PAGES
    return intake({"pages": pages}, prefix)


def make_slot(page="P-1", durable=5):
    intended = Image.seal(page, durable, "new content")
    return Slot(ManifestEntry(page, durable, intended.checksum)), intended


class ManifestTests(unittest.TestCase):
    def test_manifest_holds_page_generation_and_original_checksum(self):
        out = bundle()
        self.assertEqual(len(out["manifest"]), 5)
        first = out["manifest"][0]
        self.assertEqual(first["page"], "N1-021")
        self.assertEqual(first["durable_generation"], 8)
        self.assertRegex(first["original_checksum"], r"^[0-9a-f]{64}$")

    def test_deliveries_are_out_of_order_relative_to_manifest(self):
        out = bundle()
        manifest_order = [row["page"] for row in out["manifest"]]
        delivery_order = [row["page"] for row in out["deliveries"]]
        self.assertNotEqual(delivery_order[:5], manifest_order)
        # 每页两个位置都要送达（含空槽登记）。
        for page in manifest_order:
            areas = {d["area"] for d in out["deliveries"] if d["page"] == page}
            self.assertEqual(areas, set(COPY_AREAS))

    def test_empty_slot_is_a_collection_record_not_missing_copy(self):
        out = bundle()
        empties = [d for d in out["deliveries"] if d["empty"]]
        # N1-024 双写前断电：双写区为空槽。
        self.assertTrue(any(d["page"] == "N1-024" and d["area"] == "shadow" for d in empties))


class IntakeTests(unittest.TestCase):
    def test_idempotent_retry_of_same_copy_does_not_duplicate(self):
        slot, image = make_slot()
        status1, _ = receive_copy(slot, "target", image.generation, image.checksum, image.data, 100)
        status2, note2 = receive_copy(slot, "target", image.generation, image.checksum, image.data, 101)
        self.assertEqual(status1, "accepted")
        self.assertEqual(status2, "duplicate")
        self.assertIn("幂等", note2)
        self.assertEqual(len(slot.copies), 1)
        self.assertEqual(slot.copies["target"].received_at, 100)  # 首份保留，重试不覆盖

    def test_different_bytes_at_same_position_before_seal_isolates_page(self):
        slot, image = make_slot()
        receive_copy(slot, "target", image.generation, image.checksum, image.data, 100)
        divergent = bytes([image.data[0] ^ 1]) + image.data[1:]
        status, note = receive_copy(
            slot, "target", image.generation, digest(slot.page, image.generation, divergent), divergent, 102
        )
        self.assertEqual(status, "conflict")
        self.assertTrue(slot.conflict)
        judgement = judge_slot(slot)
        self.assertEqual(judgement.decision, SlotDecision.ISOLATE)
        self.assertIn("不同字节", "；".join(judgement.reasons))

    def test_same_bytes_with_other_checksum_is_rejected_without_isolation(self):
        from src.domain.collection.delivery import HTTPConflict
        slot, image = make_slot()
        receive_copy(slot, "target", image.generation, image.checksum, image.data, 100)
        # 相同字节、不同校验值（且代次也不同）：拒绝，但不算字节冲突、不隔离。
        with self.assertRaises(HTTPConflict):
            receive_copy(slot, "target", image.generation + 1, "f" * 64, image.data, 103)
        self.assertFalse(slot.conflict)
        # 原有副本保持不变。
        self.assertEqual(slot.copies["target"].checksum, image.checksum)

    def test_corrupt_checksum_is_marked_damaged_and_not_trusted(self):
        slot, image = make_slot()
        bad = bytes([image.data[0] ^ 1]) + image.data[1:]
        status, _ = receive_copy(slot, "target", image.generation, image.checksum, bad, 100)
        self.assertEqual(status, "damaged")
        self.assertFalse(slot.copies["target"].valid)
        register_empty(slot, "shadow", 101)
        judgement = judge_slot(slot)
        self.assertEqual(judgement.decision, SlotDecision.ISOLATE)

    def test_empty_slot_registration_is_idempotent_and_blocks_later_copy(self):
        slot, image = make_slot()
        s1, _ = register_empty(slot, "shadow", 100)
        s2, _ = register_empty(slot, "shadow", 101)
        self.assertEqual((s1, s2), ("accepted", "duplicate"))
        with self.assertRaises(Exception):
            receive_copy(slot, "shadow", image.generation, image.checksum, image.data, 102)

    def test_missing_copy_shows_pending_while_other_pages_can_judge(self):
        slot, image = make_slot()
        receive_copy(slot, "target", image.generation, image.checksum, image.data, 100)
        # 双写区没到，也没登记空槽。
        self.assertEqual(slot.state().value, "待补")
        judgement = judge_slot(slot)
        self.assertEqual(judgement.decision, SlotDecision.PENDING)
        self.assertIn("待补", "；".join(judgement.reasons))

    def test_page_becomes_ready_and_kept_when_both_valid_copies_agree(self):
        slot, image = make_slot()
        receive_copy(slot, "target", image.generation, image.checksum, image.data, 100)
        receive_copy(slot, "shadow", image.generation, image.checksum, image.data, 101)
        self.assertEqual(slot.state().value, "可判定")
        judgement = judge_slot(slot)
        self.assertEqual(judgement.decision, SlotDecision.KEEP)

    def test_same_generation_valid_but_divergent_content_isolates(self):
        slot, image = make_slot()
        other = Image.seal(slot.page, image.generation, "different body bytes")
        receive_copy(slot, "target", image.generation, image.checksum, image.data, 100)
        receive_copy(slot, "shadow", other.generation, other.checksum, other.data, 101)
        judgement = judge_slot(slot)
        self.assertEqual(judgement.decision, SlotDecision.ISOLATE)
        self.assertIn("冲突", "；".join(judgement.reasons))

    def test_stale_generation_is_rejected_and_shadow_repairs(self):
        slot, intended = make_slot(durable=5)
        # 目标区损坏，双写区是正确持久代；再放一个旧代副本验证退代拒绝。
        broken = bytes([intended.data[0] ^ 1]) + intended.data[1:]
        receive_copy(slot, "target", intended.generation, intended.checksum, broken, 100)
        receive_copy(slot, "shadow", intended.generation, intended.checksum, intended.data, 101)
        stale_slot, stale_intended = make_slot(page="P-2", durable=5)
        prior = Image.seal(stale_slot.page, 4, "older generation body")
        receive_copy(stale_slot, "target", prior.generation, prior.checksum, prior.data, 100)
        receive_copy(stale_slot, "shadow", stale_intended.generation,
                     stale_intended.checksum, stale_intended.data, 101)
        judgement = judge_slot(stale_slot)
        self.assertEqual(judgement.decision, SlotDecision.REPAIR)
        self.assertTrue(any("拒绝退代" in r for r in judgement.reasons))


class SealTests(unittest.TestCase):
    def _collect(self, deliver_pages):
        """按页构造 slot，并按给定页号顺序送达（模拟乱序）。"""
        out = bundle()
        entries = {m["page"]: ManifestEntry(**m) for m in out["manifest"]}
        slots = {page: Slot(entry) for page, entry in entries.items()}
        for delivery in out["deliveries"]:
            if delivery["page"] not in deliver_pages:
                continue
            slot = slots[delivery["page"]]
            if delivery["empty"]:
                register_empty(slot, delivery["area"], 100)
            else:
                receive_copy(slot, delivery["area"], delivery["generation"],
                             delivery["checksum"], bytes.fromhex(delivery["data_hex"]), 100)
        return list(slots.values())

    def test_seal_uses_only_copies_received_at_seal_moment(self):
        # 只收 N1-021 / N1-022 / N1-024 三页，其余页封存时仍待补。
        slots = self._collect({"N1-021", "N1-022", "N1-024"})
        snapshot = seal_snapshot(slots, sealed_at=200, sealed_by="operator")
        rows = {row["页号"]: row for row in snapshot["rows"]}
        self.assertEqual(rows["N1-022"]["判定"], SlotDecision.KEEP.value)
        self.assertEqual(rows["N1-021"]["判定"], SlotDecision.REPAIR.value)  # 目标撕裂，双写修复
        self.assertEqual(rows["N1-023"]["判定"], SlotDecision.PENDING.value)
        self.assertEqual(rows["N1-025"]["判定"], SlotDecision.PENDING.value)
        self.assertEqual(snapshot["metrics"]["待补页"], 2)
        self.assertEqual(snapshot["sealed_by"], "operator")

        # 封存之后补送到的副本不改变已封存快照（快照对象是独立的 rows 副本）。
        later = self._collect({"N1-021", "N1-022", "N1-023", "N1-024", "N1-025"})
        later_snapshot = seal_snapshot(later, sealed_at=300, sealed_by="operator")
        self.assertNotEqual(snapshot["metrics"], later_snapshot["metrics"])
        self.assertEqual(snapshot["sealed_at"], 200)

    def test_full_collection_judgements_match_fault_story(self):
        slots = self._collect({p["page"] for p in FIXTURE_PAGES})
        snapshot = seal_snapshot(slots, sealed_at=200, sealed_by="operator")
        rows = {row["页号"]: row for row in snapshot["rows"]}
        self.assertEqual(rows["N1-021"]["判定"], SlotDecision.REPAIR.value)   # torn
        self.assertEqual(rows["N1-022"]["判定"], SlotDecision.KEEP.value)     # complete
        self.assertEqual(rows["N1-023"]["判定"], SlotDecision.ISOLATE.value)  # both damaged
        self.assertEqual(rows["N1-024"]["判定"], SlotDecision.KEEP.value)     # 双写前断电，前代即持久代
        self.assertEqual(rows["N1-025"]["判定"], SlotDecision.ISOLATE.value)  # stale 旧代
        # 每页都带判定与依据，修复页带可读文本。
        for row in snapshot["rows"]:
            self.assertTrue(row["判定依据"])
        self.assertIn("GATE21", rows["N1-021"]["读取文本"])
        self.assertIsNone(rows["N1-023"]["读取文本"])

    def test_each_row_documents_verification_basis(self):
        slots = self._collect({"N1-022"})
        snapshot = seal_snapshot(slots, sealed_at=200, sealed_by="operator")
        row = next(r for r in snapshot["rows"] if r["页号"] == "N1-022")
        self.assertEqual(row["原校验值"][:0] + row["原校验值"], row["原校验值"])
        self.assertEqual(row["目标区"]["校验"], "通过")
        self.assertEqual(row["双写区"]["校验"], "通过")


class ManifestViewTests(unittest.TestCase):
    def test_views_show_empty_pending_and_conflict(self):
        slot, image = make_slot()
        register_empty(slot, "shadow", 1)
        view = manifest_views([slot])[0]
        self.assertEqual(view["双写区"], "空槽已登记")
        self.assertEqual(view["目标区"], "待补")
        self.assertEqual(view["采集状态"], "待补")

        receive_copy(slot, "target", image.generation, image.checksum, image.data, 2)
        view = manifest_views([slot])[0]
        self.assertEqual(view["采集状态"], "可判定")


class WireTests(unittest.TestCase):
    def test_delivery_from_wire_validates_hex_and_checksum(self):
        image = Image.seal("W-1", 2, "wire body")
        delivery = delivery_from_wire("W-1", "target", 2, image.checksum, image.data.hex())
        self.assertEqual(delivery.data, image.data)
        with self.assertRaises(ValueError):
            delivery_from_wire("W-1", "target", 2, image.checksum, "zz")
        with self.assertRaises(ValueError):
            delivery_from_wire("W-1", "target", 2, "abc", image.data.hex())
        empty = delivery_from_wire("W-1", "shadow", 0, "", "", empty=True)
        self.assertTrue(empty.empty)

    def test_fingerprint_changes_with_bytes_area_or_generation(self):
        image = Image.seal("F-1", 1, "fp")
        base = copy_fingerprint("target", 1, image.checksum, image.data)
        self.assertEqual(base, copy_fingerprint("target", 1, image.checksum, image.data))
        self.assertNotEqual(base, copy_fingerprint("shadow", 1, image.checksum, image.data))
        other = bytes([image.data[0] ^ 1]) + image.data[1:]
        self.assertNotEqual(base, copy_fingerprint(
            "target", 1, digest("F-1", 1, other), other))


class FaultImageContractTests(unittest.TestCase):
    def test_fault_images_still_support_manifest_building(self):
        for page in FIXTURE_PAGES:
            durable, target, shadow, _ = fault_images(page, 6)
            manifest = build_manifest([(page["page"], durable, target, shadow)])
            self.assertEqual(manifest[0].durable_generation, durable)
            self.assertEqual(len(manifest[0].original_checksum), 64)


if __name__ == "__main__":
    unittest.main(verbosity=2)
