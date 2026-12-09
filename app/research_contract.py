"""Versioned input contract for general AKShare and AKQuant research runs."""

import ast
import ipaddress
import re
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator, model_validator

from app.flow import Flow


SAFE_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,79}$")
UNSAFE_KEY = re.compile(r"(^|_)(path|file|dir|url|uri|host|proxy|token|secret|password|key)(_|$)", re.I)


def validate_value(value, depth=0):
    if depth > 5:
        raise ValueError("数据参数嵌套过深")
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or UNSAFE_KEY.search(key):
                raise ValueError(f"不允许的参数名：{key}")
            validate_value(item, depth + 1)
    elif isinstance(value, list):
        if len(value) > 200:
            raise ValueError("单个参数列表过长")
        for item in value:
            validate_value(item, depth + 1)
    elif isinstance(value, str):
        if len(value) > 500 or any(c in value for c in ("/", "\\", "\x00")):
            raise ValueError("数据参数不能包含路径或 URL")
        parsed = urlparse(value)
        if parsed.scheme or parsed.netloc:
            raise ValueError("数据参数不能指定网络地址")
        try:
            ipaddress.ip_address(value)
        except ValueError:
            pass
        else:
            raise ValueError("数据参数不能指定 IP 地址")
    elif value is not None and not isinstance(value, (bool, int, float)):
        raise ValueError("数据参数必须是 JSON 基本类型")


class DataSource(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,39}$")
    function: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,79}$")
    kwargs: dict = Field(default_factory=dict)
    description: str = Field(default="", max_length=500)
    symbol: str = Field(default="", max_length=100)
    frequency: str = Field(default="", max_length=100)
    adjustment: str = Field(default="", max_length=100)
    fields: list[str] = Field(default_factory=list, max_length=100)

    @field_validator("kwargs")
    @classmethod
    def safe_kwargs(cls, value):
        validate_value(value)
        return value


class DataManifest(BaseModel):
    sources: list[DataSource] = Field(min_length=1, max_length=20)
    notes: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def unique_ids(self):
        if len({source.id for source in self.sources}) != len(self.sources):
            raise ValueError("数据源 ID 重复")
        return self


class ResearchRequest(BaseModel):
    flow: Flow
    manifest: DataManifest
    code: str = Field(min_length=1, max_length=60000)
    title: str = Field(default="", max_length=120)

    @field_validator("code")
    @classmethod
    def valid_python(cls, code):
        ast.parse(code)
        return code
