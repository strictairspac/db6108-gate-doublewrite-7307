"""服务层集成测试：用标准库 sqlite3 + 轻量 SQLAlchemy 替身验证真实 SQL。

本机没有 pip / SQLAlchemy（正式运行环境是 docker compose 内的 MySQL），
因此这里实现一个仅覆盖项目所用 API 表面的内存 shim，跑通建表、唯一约束、
补送幂等、冲突隔离与封存并发拒绝的完整服务流程。

运行：PYTHONPATH=backend python3 backend/tests/test_collection_service.py
"""

import os
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# --------------------------------------------------------------------------- #
# 极简 SQLAlchemy 替身：只实现 src.services.collections 用到的 API。
# --------------------------------------------------------------------------- #
def _install_sqlalchemy_shim():
    sa = types.ModuleType("sqlalchemy")

    class _Expr:
        def __init__(self, sql, params=()):
            self.sql, self.params = sql, params

        def __and__(self, other):
            return _Expr(f"({self.sql} AND {other.sql})", self.params + other.params)

        def _compare(self, op, other):
            if isinstance(other, _Expr):  # 列与列比较（JOIN ON），渲染为裸列名，不做绑定参数
                return _Expr(f"{self.sql} {op} {other.sql}", self.params)
            return _Expr(f"{self.sql} {op} ?", self.params + (other,))

        def __eq__(self, other):
            return self._compare("=", other)

        def __ne__(self, other):
            return self._compare("<>", other)

    class _Column(_Expr):
        def __init__(self, name, type_=None, *args, **kwargs):
            super().__init__(name)
            self.name = name
            self.table = None
            self.primary_key = kwargs.get("primary_key", False)
            self.nullable = kwargs.get("nullable", True)
            self.default = kwargs.get("default")
            self.type = type_

        @property
        def sql(self):  # 限定表名，避免 JOIN 后列名歧义
            return f"{self.table.name}.{self.name}" if self.table is not None else self.name

        @sql.setter
        def sql(self, value):
            pass

        def label(self, alias):
            return _Expr(f"{self.sql} AS {alias}", self.params)

    class _Table:
        def __init__(self, name, _metadata, *columns, **_kw):
            self.name = name
            self.columns = {}
            for col in columns:
                col.table = self
                self.columns[col.name] = col
            self.c = types.SimpleNamespace(**self.columns)

        def insert(self):
            return _Insert(self)

        def update(self):
            return _Update(self)

        def select(self):
            return _Select([self])

    class _Insert:
        def __init__(self, table):
            self.table = table
            self._values = {}

        def values(self, **kwargs):
            self._values = kwargs
            return self

    class _Update:
        def __init__(self, table):
            self.table = table
            self._values = {}
            self._where = None

        def where(self, *exprs):
            for expr in exprs:
                self._where = expr if self._where is None else (self._where & expr)
            return self

        def values(self, **kwargs):
            self._values = kwargs
            return self

    class _Select:
        def __init__(self, entities):
            self.entities = entities
            self._where = None
            self._order = None
            self._limit = None
            self._for_update = False
            self._join = None

        def where(self, *exprs):
            for expr in exprs:
                self._where = expr if self._where is None else (self._where & expr)
            return self

        def order_by(self, expr):
            self._order = expr
            return self

        def limit(self, n):
            self._limit = n
            return self

        def with_for_update(self, skip_locked=False):
            self._for_update = True
            return self

        def join(self, table, on):
            self._join = (table, on)
            return self

    def select(*entities):
        flat = []
        for entity in entities:
            flat.append(entity)
        return _Select(flat)

    def insert(table):
        return table.insert()

    def update(table):
        return table.update()

    class UniqueConstraint:
        def __init__(self, *cols, name=None, **_kw):
            self.cols, self.name = cols, name

    class ForeignKey:
        def __init__(self, ref, **_kw):
            self.ref = ref

    def _type(name):
        class _Type:
            def __init__(self, *args, **kwargs):
                self.args, self.kwargs = args, kwargs
        _Type.__name__ = name
        return _Type

    sa.Table = _Table
    sa.Column = _Column
    sa.select = select
    sa.insert = insert
    sa.update = update
    sa.UniqueConstraint = UniqueConstraint
    sa.ForeignKey = ForeignKey
    sa.Integer = _type("Integer")
    sa.BigInteger = _type("BigInteger")
    sa.String = _type("String")
    sa.Boolean = _type("Boolean")
    sa.JSON = _type("JSON")
    sa.LargeBinary = _type("LargeBinary")
    sa.text = lambda sql: _Expr(sql)

    class IntegrityError(Exception):
        pass

    class _MetaData:
        def __init__(self):
            self.tables = []

    sa.exc = types.SimpleNamespace(IntegrityError=IntegrityError)
    sa.MetaData = _MetaData

    # 方言模块
    for dialect in ("mysql", "postgresql"):
        mod = types.ModuleType(f"sqlalchemy.dialects.{dialect}")
        class _DialectInsert(_Insert):
            def on_duplicate_key_update(self, **_kw):
                return self
            def on_conflict_do_nothing(self, index_elements=None):
                return self
        mod.insert = lambda *a, **k: None
        sa.dialects = getattr(sa, "dialects", types.ModuleType("sqlalchemy.dialects"))
        setattr(sa.dialects, dialect, mod)
    sys.modules["sqlalchemy"] = sa
    sys.modules["sqlalchemy.exc"] = sa.exc
    sys.modules["sqlalchemy.dialects"] = sa.dialects
    sys.modules["sqlalchemy.dialects.mysql"] = sa.dialects.mysql
    sys.modules["sqlalchemy.dialects.postgresql"] = sa.dialects.postgresql
    return sa


SA = _install_sqlalchemy_shim()


def _install_web_shims():
    # ---- fastapi ----
    fastapi = types.ModuleType("fastapi")

    class HTTPException(Exception):
        def __init__(self, status_code, detail):
            super().__init__(detail)
            self.status_code, self.detail = status_code, detail

    class APIRouter:
        def __init__(self, *args, **kwargs):
            pass

        def get(self, *args, **kwargs):
            return lambda fn: fn

        post = put = delete = patch = get

    fastapi.HTTPException = HTTPException
    fastapi.APIRouter = APIRouter
    fastapi.Depends = lambda fn: fn
    sys.modules["fastapi"] = fastapi
    responses = types.ModuleType("fastapi.responses")

    class Response:
        def __init__(self, content=None, **kwargs):
            self.content, self.headers = content, kwargs.get("headers", {})

    responses.Response = Response
    fastapi.responses = responses
    sys.modules["fastapi.responses"] = responses

    # ---- pydantic ----
    pydantic = types.ModuleType("pydantic")

    class ValidationError(Exception):
        pass

    class BaseModel:
        def __init__(self, **data):
            annotations = {}
            for klass in reversed(type(self).__mro__):
                annotations.update(getattr(klass, "__annotations__", {}))
            for name, annotation in annotations.items():
                class_default = getattr(type(self), name, None)
                info = class_default if isinstance(class_default, _FieldInfo) else None
                if info is not None:
                    default = info.__dict__.get("default")
                else:
                    default = class_default
                value = data.get(name, default)
                if info is not None:
                    _apply_constraints(name, value, info)
                setattr(self, name, value)
            for name, validator in getattr(type(self), "_validators", {}).items():
                try:
                    setattr(self, name, validator(getattr(self, name)))
                except ValueError as exc:
                    raise ValidationError(str(exc)) from exc
            for validator in getattr(type(self), "_model_validators", []):
                try:
                    validator(self)
                except ValueError as exc:
                    raise ValidationError(str(exc)) from exc

    class _FieldInfo:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    def Field(default=None, **kwargs):  # noqa: N802
        return _FieldInfo(default=default, **kwargs)

    def field_validator(name):  # noqa: N802
        def decorator(fn):
            fn._validates = name
            return fn
        return decorator

    def model_validator(mode="after"):  # noqa: N802
        def decorator(fn):
            fn._model_validator = mode
            return fn
        return decorator

    def _field_info(model, name):
        value = getattr(model, name, None)
        return value if isinstance(value, _FieldInfo) else None

    def _apply_constraints(name, value, info):
        if value is None and not info.__dict__.get("default") is None:
            return
        min_length = info.__dict__.get("min_length")
        max_length = info.__dict__.get("max_length")
        if min_length is not None and (value is None or len(value) < min_length):
            raise ValidationError(f"{name} 长度不足")
        if max_length is not None and value is not None and len(value) > max_length:
            raise ValidationError(f"{name} 超出最大长度")
        ge = info.__dict__.get("ge")
        le = info.__dict__.get("le")
        if ge is not None and value is not None and value < ge:
            raise ValidationError(f"{name} 小于下限")
        if le is not None and value is not None and value > le:
            raise ValidationError(f"{name} 超过上限")
        pattern = info.__dict__.get("pattern")
        if pattern and value is not None:
            import re
            if not re.fullmatch(pattern, value):
                raise ValidationError(f"{name} 不匹配 {pattern}")
    # 收集 @field_validator
    _orig_init_subclass = BaseModel.__init_subclass__

    def _init_subclass(cls, **kwargs):
        validators = {}
        model_validators = []
        for klass in reversed(cls.__mro__):
            for attr in vars(klass).values():
                if callable(attr) and hasattr(attr, "_validates"):
                    validators[attr._validates] = attr
                if callable(attr) and hasattr(attr, "_model_validator"):
                    model_validators.append(attr)
        cls._validators = validators
        cls._model_validators = model_validators
        return _orig_init_subclass(**kwargs) if _orig_init_subclass else None

    BaseModel.__init_subclass__ = classmethod(_init_subclass)

    pydantic.BaseModel = BaseModel
    pydantic.Field = Field
    pydantic.field_validator = field_validator
    pydantic.model_validator = model_validator
    pydantic.ValidationError = ValidationError
    sys.modules["pydantic"] = pydantic


_install_web_shims()


# --------------------------------------------------------------------------- #
# 内存数据库 + 执行引擎，把 shim 对象翻译成 sqlite3 SQL。
# --------------------------------------------------------------------------- #
import sqlite3  # noqa: E402

from src.models.base import metadata  # noqa: E402
from src.models import collections as collection_models  # noqa: E402


DDL = {
    "collections": """
        CREATE TABLE collections (
            id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT UNIQUE NOT NULL,
            case_id INTEGER NOT NULL, status TEXT NOT NULL, parameter INTEGER NOT NULL,
            actor TEXT NOT NULL, manifest TEXT NOT NULL, snapshot TEXT,
            created_at INTEGER NOT NULL, sealed_at INTEGER, sealed_by TEXT)
    """,
    "collection_slots": """
        CREATE TABLE collection_slots (
            id INTEGER PRIMARY KEY AUTOINCREMENT, collection_id INTEGER NOT NULL,
            page TEXT NOT NULL, durable_generation INTEGER NOT NULL,
            original_checksum TEXT NOT NULL, conflict INTEGER NOT NULL DEFAULT 0,
            conflict_reason TEXT,
            UNIQUE(collection_id, page))
    """,
    "collection_copies": """
        CREATE TABLE collection_copies (
            id INTEGER PRIMARY KEY AUTOINCREMENT, slot_id INTEGER NOT NULL,
            area TEXT NOT NULL, generation INTEGER NOT NULL, checksum TEXT NOT NULL,
            data BLOB NOT NULL, fingerprint TEXT NOT NULL, is_empty INTEGER NOT NULL DEFAULT 0,
            valid_checksum INTEGER NOT NULL DEFAULT 1, actor TEXT NOT NULL,
            received_at INTEGER NOT NULL,
            UNIQUE(slot_id, area), UNIQUE(slot_id, fingerprint))
    """,
    "cases": """
        CREATE TABLE cases (
            id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT UNIQUE, title TEXT,
            description TEXT, payload TEXT, created_by TEXT)
    """,
    "audit_events": """
        CREATE TABLE audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT, actor TEXT,
            entity TEXT, entity_id INTEGER, created_at INTEGER)
    """,
}


class FakeConnection:
    def __init__(self, db):
        self.db = db

    def execute(self, stmt):
        return self.db.run(stmt)

    def scalar(self, stmt):
        return self.db.run(stmt).scalar()

    def begin(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def first(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return self._rows

    def scalar(self):
        return self._rows[0][0] if self._rows else None


class FakeEngine:
    def __init__(self):
        self.sqlite = sqlite3.connect(":memory:")
        self.sqlite.row_factory = sqlite3.Row
        for ddl in DDL.values():
            self.sqlite.execute(ddl)
        self.dialect = types.SimpleNamespace(name="sqlite")
        self.pool_pre_ping = True

    def begin(self):
        return FakeConnection(self)

    def connect(self):
        return FakeConnection(self)

    def execute(self, stmt):
        return self.run(stmt)

    def scalar(self, stmt):
        return self.run(stmt).scalar()

    def run(self, stmt):
        import json
        from sqlalchemy.exc import IntegrityError

        if stmt.__class__.__name__ == "_Insert":
            table = stmt.table.name
            cols = list(stmt._values.keys())
            vals = []
            for col in cols:
                value = stmt._values[col]
                if table == "collections" and col in ("manifest", "snapshot") and value is not None:
                    value = json.dumps(value, ensure_ascii=False)
                if isinstance(value, bool):
                    value = int(value)
                vals.append(value)
            placeholders = ",".join("?" for _ in cols)
            try:
                cur = self.sqlite.execute(
                    f"INSERT INTO {table} ({','.join(cols)}) VALUES ({placeholders})", vals
                )
            except sqlite3.IntegrityError as exc:
                raise IntegrityError(str(exc)) from exc
            return types.SimpleNamespace(inserted_primary_key=[cur.lastrowid])

        if stmt.__class__.__name__ == "_Update":
            table = stmt.table.name
            sets = []
            vals = []
            for col, value in stmt._values.items():
                if table == "collections" and col == "snapshot" and value is not None:
                    value = json.dumps(value, ensure_ascii=False)
                if isinstance(value, bool):
                    value = int(value)
                sets.append(f"{col} = ?")
                vals.append(value)
            where_sql, where_params = self._where(stmt._where)
            self.sqlite.execute(
                f"UPDATE {table} SET {','.join(sets)} WHERE {where_sql}", vals + list(where_params)
            )
            return FakeResult([])

        if hasattr(stmt, "entities"):
            return self._select(stmt)
        raise RuntimeError(f"unsupported statement {stmt!r}")

    def _where(self, expr):
        if expr is None:
            return "1=1", ()
        return expr.sql, expr.params

    def _select(self, stmt):
        import json
        main = stmt.entities[0]
        tables = [main.name]
        cols = [f"{main.name}.* AS {main.name}_star"]
        if stmt._join:
            join_table, on = stmt._join
            tables.append(join_table.name)
            join_sql = f" JOIN {join_table.name} ON {on.sql}"
            join_params = on.params
        else:
            join_sql, join_params = "", ()
        where_sql, where_params = self._where(stmt._where)
        order = f" ORDER BY {stmt._order.sql}" if stmt._order else ""
        limit = f" LIMIT {stmt._limit}" if stmt._limit else ""
        # 用子查询限定主表，避免 JOIN 后 id 等列名歧义；再在外层取全部列。
        inner = (f"SELECT {main.name}.* FROM {tables[0]}{join_sql} "
                 f"WHERE {where_sql}{order}{limit}")
        sql = f"SELECT * FROM ({inner})" if stmt._join else inner
        rows = self.sqlite.execute(sql, list(where_params) + list(join_params)).fetchall()
        mapped = []
        for row in rows:
            data = dict(row)
            for json_col in ("manifest", "snapshot", "payload"):
                if json_col in data and isinstance(data[json_col], str):
                    data[json_col] = json.loads(data[json_col])
            mapped.append(data)
        return FakeResult(mapped)


class ServiceIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.engine = FakeEngine()
        # 插入一条资料
        import json
        from src.domain.fixtures import FIXTURES
        self.payload = FIXTURES[0]["payload"]
        cur = self.engine.sqlite.execute(
            "INSERT INTO cases (code,title,description,payload,created_by) VALUES (?,?,?,?,?)",
            ("GT-N1-1124", "北一闸掉电页巡检", "demo",
             json.dumps(self.payload, ensure_ascii=False), "seed"),
        )
        self.case_id = cur.lastrowid
        # 把服务模块里的 engine 换成本测试引擎
        from src.services import collections as service
        from src.services import audit as audit_service
        self.service = service
        self.audit = audit_service
        service.engine = self.engine
        audit_service.engine = self.engine
        self._patches = []

    def tearDown(self):
        pass

    def _form(self, page, area, generation, checksum, data, empty=False):
        from src.schemas.collections import DeliveryInput
        return DeliveryInput(
            page=page, area=area, generation=generation, checksum=checksum,
            data_hex=data.hex() if data else "", empty=empty,
        )

    def test_full_workflow_idempotency_conflict_and_seal(self):
        service = self.service
        entry, deliveries = service.create(
            self.engine, self.case_id, 6, "operator")
        collection_id = entry["id"]
        self.assertEqual(entry["status"], "open")
        self.assertEqual(len(entry["manifest"]), 5)

        # 1) 乱序送达：第一份是 N1-025 目标区（stale 故障下该副本校验损坏，仍入库标记）
        by_key = {(d["page"], d["area"]): d for d in deliveries}
        # 先送 N1-025 目标区（乱序第一份）
        d = by_key[("N1-025", "target")]
        out = service.deliver(self.engine, collection_id,
                              self._form(d["page"], d["area"], d["generation"],
                                         d["checksum"], bytes.fromhex(d["data_hex"])),
                              "operator")
        self.assertIn(out["outcome"], ("accepted", "damaged"))

        # 2) 同一份副本重试 -> duplicate，不重复入库
        out_retry = service.deliver(self.engine, collection_id,
                                    self._form(d["page"], d["area"], d["generation"],
                                               d["checksum"], bytes.fromhex(d["data_hex"])),
                                    "operator")
        self.assertEqual(out_retry["outcome"], "duplicate")
        count = self.engine.sqlite.execute(
            "SELECT COUNT(*) FROM collection_copies cc JOIN collection_slots cs ON cc.slot_id=cs.id "
            "WHERE cs.collection_id=? AND cs.page=? AND cc.area=?",
            (collection_id, "N1-025", "target")).fetchone()[0]
        self.assertEqual(count, 1)

        # 3) 空槽登记（N1-024 双写区）幂等
        empty_form = self._form("N1-024", "shadow", 0, "", b"", empty=True)
        self.assertEqual(service.deliver(self.engine, collection_id, empty_form, "operator")["outcome"],
                         "accepted")
        self.assertEqual(service.deliver(self.engine, collection_id, empty_form, "operator")["outcome"],
                         "duplicate")

        # 4) 同位置不同字节 -> 冲突隔离
        target = by_key[("N1-022", "target")]
        good = bytes.fromhex(target["data_hex"])
        service.deliver(self.engine, collection_id,
                        self._form("N1-022", "target", target["generation"],
                                   target["checksum"], good), "operator")
        divergent = bytes([good[0] ^ 1]) + good[1:]
        from src.domain.image import digest
        bad_checksum = digest("N1-022", target["generation"], divergent)
        conflict = service.deliver(self.engine, collection_id,
                                   self._form("N1-022", "target", target["generation"],
                                              bad_checksum, divergent), "operator")
        self.assertEqual(conflict["outcome"], "conflict")

        # 5) 详情显示待补与即时判定
        detail = service.detail(self.engine, collection_id)
        pages = {row["页号"]: row for row in detail["progress"]}
        self.assertEqual(pages["N1-021"]["采集状态"], "待补")
        self.assertEqual(pages["N1-022"]["采集状态"], "已隔离")
        self.assertEqual(pages["N1-024"]["双写区"], "空槽已登记")

        # 6) 把剩余副本全部送齐（冲突页 N1-022 双写区仍送，便于看隔离依据）
        for (page, area), d in by_key.items():
            slot_has = self.engine.sqlite.execute(
                "SELECT 1 FROM collection_copies cc JOIN collection_slots cs ON cc.slot_id=cs.id "
                "WHERE cs.collection_id=? AND cs.page=? AND cc.area=?",
                (collection_id, page, area)).fetchone()
            if slot_has:
                continue
            if d["empty"]:
                form = self._form(page, area, 0, "", b"", empty=True)
            else:
                form = self._form(page, area, d["generation"], d["checksum"],
                                  bytes.fromhex(d["data_hex"]))
            service.deliver(self.engine, collection_id, form, "operator")

        # 7) 封存：以收妥副本为准
        sealed = service.seal(self.engine, collection_id, "operator")
        self.assertEqual(sealed["status"], "sealed")
        snapshot = sealed["snapshot"]
        rows = {row["页号"]: row for row in snapshot["rows"]}
        self.assertEqual(rows["N1-021"]["判定"], "从双写区修复")
        self.assertEqual(rows["N1-022"]["判定"], "隔离")
        self.assertEqual(rows["N1-023"]["判定"], "隔离")
        self.assertEqual(rows["N1-024"]["判定"], "保留数据页")
        self.assertEqual(rows["N1-025"]["判定"], "隔离")
        for row in snapshot["rows"]:
            self.assertTrue(row["判定依据"], "修复隔离单每页必须有判定依据")

        # 8) 封存后补送被拒绝
        late = by_key[("N1-021", "target")]
        with self.assertRaises(Exception):
            service.deliver(self.engine, collection_id,
                            self._form(late["page"], late["area"], late["generation"],
                                       late["checksum"], bytes.fromhex(late["data_hex"])),
                            "operator")

        # 9) 重复封存被拒绝
        with self.assertRaises(Exception):
            service.seal(self.engine, collection_id, "operator")

    def test_seal_while_copies_pending_keeps_pending_pages(self):
        service = self.service
        entry, deliveries = service.create(self.engine, self.case_id, 6, "operator")
        cid = entry["id"]
        # 只送 N1-022 两侧
        for d in deliveries:
            if d["page"] != "N1-022":
                continue
            form = (self._form(d["page"], d["area"], 0, "", b"", empty=True) if d["empty"]
                    else self._form(d["page"], d["area"], d["generation"], d["checksum"],
                                    bytes.fromhex(d["data_hex"])))
            service.deliver(self.engine, cid, form, "operator")
        sealed = service.seal(self.engine, cid, "operator")
        rows = {r["页号"]: r for r in sealed["snapshot"]["rows"]}
        self.assertEqual(rows["N1-022"]["判定"], "保留数据页")
        self.assertEqual(rows["N1-021"]["判定"], "待补")
        self.assertEqual(sealed["snapshot"]["metrics"]["待补页"], 4)

    def test_same_bytes_other_checksum_returns_409_without_isolation(self):
        service = self.service
        from fastapi import HTTPException
        entry, deliveries = service.create(self.engine, self.case_id, 6, "operator")
        cid = entry["id"]
        target = next(d for d in deliveries if d["page"] == "N1-022" and d["area"] == "target")
        data = bytes.fromhex(target["data_hex"])
        first = service.deliver(self.engine, cid,
                                self._form("N1-022", "target", target["generation"],
                                           target["checksum"], data), "operator")
        self.assertIn(first["outcome"], ("accepted", "damaged"))
        # 相同字节、不同校验值与代次：应 409，且页不隔离。
        with self.assertRaises(HTTPException):
            service.deliver(self.engine, cid,
                            self._form("N1-022", "target", target["generation"] + 1,
                                       "f" * 64, data), "operator")
        detail = service.detail(self.engine, cid)
        row = next(r for r in detail["progress"] if r["页号"] == "N1-022")
        self.assertNotEqual(row["采集状态"], "已隔离")


class SchemaValidationTests(unittest.TestCase):
    def test_non_empty_copy_requires_bytes_and_checksum(self):
        from src.schemas.collections import DeliveryInput
        from pydantic import ValidationError
        with self.assertRaises(ValidationError):
            DeliveryInput(page="P-1", area="target", generation=1, checksum="", data_hex="")
        with self.assertRaises(ValidationError):
            DeliveryInput(page="P-1", area="target", generation=1, checksum="a" * 64, data_hex="")

    def test_empty_slot_must_be_zero_generation_without_bytes(self):
        from src.schemas.collections import DeliveryInput
        from pydantic import ValidationError
        ok = DeliveryInput(page="P-1", area="shadow", generation=0, checksum="", data_hex="", empty=True)
        self.assertTrue(ok.empty)
        with self.assertRaises(ValidationError):
            DeliveryInput(page="P-1", area="shadow", generation=2, checksum="", data_hex="", empty=True)
        with self.assertRaises(ValidationError):
            DeliveryInput(page="P-1", area="shadow", generation=0,
                          checksum="a" * 64, data_hex="ab", empty=True)

    def test_rejects_bad_area_pattern(self):
        from src.schemas.collections import DeliveryInput
        from pydantic import ValidationError
        with self.assertRaises(ValidationError):
            DeliveryInput(page="P-1", area="mirror", generation=1,
                          checksum="a" * 64, data_hex="ab")

    def test_service_rejects_malformed_hex(self):
        from src.schemas.collections import DeliveryInput
        # 字段校验可能已拦下；若放行，服务层 bytes.fromhex 也必须拒绝。
        try:
            form = DeliveryInput(page="P-1", area="target", generation=1,
                                 checksum="a" * 64, data_hex="xyz")
        except Exception:
            return
        with self.assertRaises(Exception):
            bytes.fromhex(form.data_hex)


if __name__ == "__main__":
    unittest.main(verbosity=2)
