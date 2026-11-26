from enum import StrEnum


class CollectionState(StrEnum):
    OPEN = "open"      # 采集中：可继续补送副本、登记空槽
    SEALED = "sealed"  # 已封存：快照不可变，补送一律拒绝
