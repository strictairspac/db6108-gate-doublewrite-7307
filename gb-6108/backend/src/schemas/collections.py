from pydantic import BaseModel, Field, field_validator, model_validator


class CollectionInput(BaseModel):
    parameter: int = Field(strict=True, ge=1, le=128)


class DeliveryInput(BaseModel):
    page: str = Field(min_length=1, max_length=32)
    area: str = Field(pattern="^(target|shadow)$")
    generation: int = Field(ge=0, le=1_000_000)
    checksum: str = Field(default="", max_length=64)
    data_hex: str = Field(default="", max_length=200_000)
    empty: bool = False

    @field_validator("page")
    @classmethod
    def check_page(cls, value):
        if not all(ch.isascii() and (ch.isalnum() or ch in "_-") for ch in value):
            raise ValueError("页号仅含 ASCII 字母、数字、连字符或下划线")
        return value

    @field_validator("data_hex")
    @classmethod
    def check_hex(cls, value):
        if value and not all(ch in "0123456789abcdefABCDEF" for ch in value):
            raise ValueError("data_hex 需为十六进制字符串")
        if len(value) % 2:
            raise ValueError("data_hex 位数需为偶数")
        return value

    @field_validator("checksum")
    @classmethod
    def check_checksum(cls, value):
        if value == "":
            return value
        if len(value) != 64 or not all(ch in "0123456789abcdef" for ch in value):
            raise ValueError("checksum 需为 64 位小写十六进制 SHA-256，空槽可留空")
        return value

    @model_validator(mode="after")
    def check_non_empty_copy(self):
        if not self.empty and (not self.data_hex or not self.checksum):
            raise ValueError("非空槽送达必须同时提供 data_hex 与 checksum")
        if self.empty and (self.data_hex or self.checksum or self.generation != 0):
            raise ValueError("空槽登记不能携带副本字节、校验值或非零代次")
        return self


class CollectionEntry(BaseModel):
    id: int
    code: str
    case_id: int
    case_title: str
    status: str
    parameter: int
    actor: str
    created_at: int
    sealed_at: int | None
    sealed_by: str | None
    manifest: list
    snapshot: dict | None
