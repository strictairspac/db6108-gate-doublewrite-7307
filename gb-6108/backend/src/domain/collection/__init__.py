"""掉电后乱序送达页的采集、补送与封存领域逻辑。

该包只依赖标准库与同项目 :mod:`src.domain.image`，便于在没有 Web/数据库
依赖的环境下直接对判定规则做单元测试。

规则口径（与验收口径一致）：

* 巡检按现场采集单核对页号、持久代和原校验值；空槽也必须有采集记录。
* 目标区/双写区副本乱序送达；同一份副本重试不重复入库（按副本指纹幂等）。
* 封存前同一位置收到不同字节即隔离该页（同代内容冲突）。
* 其他页收齐即可先行判定；副本没到显示「待补」。
* 补送与封存并发时，证据以封存那一刻已收妥的副本为准（封存生成不可变快照）。
"""

from .delivery import (
    COPY_AREAS,
    SEAL_DECISIONS,
    SlotDecision,
    build_manifest,
    copy_fingerprint,
    judge_slot,
    manifest_views,
    receive_copy,
    register_empty,
    seal_snapshot,
)
from .intake import Delivery, intake

__all__ = [
    "COPY_AREAS",
    "SEAL_DECISIONS",
    "SlotDecision",
    "Delivery",
    "build_manifest",
    "copy_fingerprint",
    "judge_slot",
    "manifest_views",
    "receive_copy",
    "register_empty",
    "seal_snapshot",
    "intake",
]
