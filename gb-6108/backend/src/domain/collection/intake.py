"""采集批次的输入校验与故障副本送达编排。

资料（case）仍沿用 ``{"pages": [...]}`` 结构，每页含 page/generation/event/
before/after。这里在原有故障注入基础上，进一步拆出「目标区/双写区各自送达
的字节副本」并给出乱序送达脚本，供演示补送、重试与封存并发。
"""

import re
from dataclasses import dataclass

from ..scenario import EVENTS, fault_images
from .delivery import ManifestEntry, build_manifest


@dataclass(frozen=True)
class Delivery:
    """一次可提交的送达动作（前端「补送一份副本」按钮对应一条）。"""

    page: str
    area: str
    generation: int
    checksum: str
    data: bytes
    label: str
    empty: bool = False


def normalize_payload(payload):
    """与 :func:`src.domain.scenario.normalize` 同口径校验资料输入。"""
    if not isinstance(payload, dict):
        raise ValueError("输入需为对象")
    pages = payload.get("pages")
    if not isinstance(pages, list) or not 1 <= len(pages) <= 80:
        raise ValueError("pages 需有 1 至 80 个日志页")
    seen = set()
    for page in pages:
        if not isinstance(page, dict):
            raise ValueError("日志页需为对象")
        key = page.get("page")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", key) or key in seen:
            raise ValueError("日志页号须唯一且仅含 1 至 32 位 ASCII 字母、数字、连字符或下划线")
        seen.add(key)
        if type(page.get("generation")) is not int or not 1 <= page["generation"] <= 1_000_000:
            raise ValueError("generation 需为 1 至 1000000 的整数")
        if page.get("event") not in EVENTS:
            raise ValueError("不支持该断电阶段")
        for field_name in ("before", "after"):
            value = page.get(field_name)
            if not isinstance(value, str) or not 1 <= len(value) <= 120:
                raise ValueError("前后日志内容须各有 1 至 120 字符")
            try:
                value.encode()
            except UnicodeEncodeError:
                raise ValueError("前后日志需为有效 UTF-8") from None
    return pages


def _images_for(page, prefix_bytes):
    """复用 scenario 的故障注入，返回采集单需要的四元组。"""
    durable, target, shadow, _written = fault_images(page, prefix_bytes)
    return page["page"], durable, target, shadow


def build_bundle(payload, prefix_bytes):
    """根据资料生成采集单与全部待送达副本。

    返回 ``(manifest, deliveries)``：deliveries 已刻意打乱顺序，模拟掉电后
    目标区与双写区原始页乱序送到；空槽以 ``empty=True`` 的送达动作表示，
    提交后成为空槽采集记录。
    """
    pages = normalize_payload(payload)
    images = [_images_for(page, prefix_bytes) for page in pages]
    manifest = build_manifest(images)
    deliveries = []
    for page_key, durable, target, shadow in images:
        deliveries.extend(_page_deliveries(page_key, target, shadow))
    # 稳定的乱序：按页号逆序、同页双写区先于目标区，保证不是采集单顺序。
    deliveries.sort(key=lambda item: (item.page, 0 if item.area == "shadow" else 1), reverse=True)
    return manifest, deliveries


def _page_deliveries(page_key, target, shadow):
    items = []
    if target is None:
        items.append(Delivery(page_key, "target", 0, "", b"", "目标区空槽（双写前断电）", empty=True))
    else:
        items.append(Delivery(
            page_key, "target", target.generation, target.checksum, target.data,
            f"目标区第{target.generation}代原始页",
        ))
    if shadow is None:
        items.append(Delivery(page_key, "shadow", 0, "", b"", "双写区空槽（未落双写）", empty=True))
    else:
        items.append(Delivery(
            page_key, "shadow", shadow.generation, shadow.checksum, shadow.data,
            f"双写区第{shadow.generation}代原始页",
        ))
    return items


def intake(payload, prefix_bytes):
    """服务层便捷入口：返回可直接序列化的采集单与送达脚本。"""
    manifest, deliveries = build_bundle(payload, prefix_bytes)
    return {
        "manifest": [_entry_view(entry) for entry in manifest],
        "deliveries": [_delivery_view(item) for item in deliveries],
    }


def _entry_view(entry: ManifestEntry):
    return {
        "page": entry.page,
        "durable_generation": entry.durable_generation,
        "original_checksum": entry.original_checksum,
    }


def _delivery_view(item: Delivery):
    view = {
        "page": item.page,
        "area": item.area,
        "generation": item.generation,
        "checksum": item.checksum,
        "label": item.label,
        "empty": item.empty,
    }
    if not item.empty:
        view["data_hex"] = item.data.hex()
        view["byte_size"] = len(item.data)
    return view


def delivery_from_wire(page, area, generation, checksum, data_hex, empty=False):
    """把 API 收到的送达请求还原为领域对象，并做十六进制与非空校验。"""
    if empty:
        return Delivery(page, area, 0, "", b"", "空槽登记", empty=True)
    if not isinstance(data_hex, str) or not re.fullmatch(r"[0-9a-fA-F]+", data_hex) or len(data_hex) % 2:
        raise ValueError("data_hex 需为偶数位十六进制字符串")
    data = bytes.fromhex(data_hex)
    if not data:
        raise ValueError("副本字节不能为空，空槽请用 empty=true 登记")
    if not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum):
        raise ValueError("checksum 需为 64 位十六进制 SHA-256")
    return Delivery(page, area, generation, checksum, data, "补送副本")
