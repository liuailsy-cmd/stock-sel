"""Semantic inputs for official-MCP research runs; legacy manifests remain valid."""

import ast
import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.flow import Flow


class DataRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,39}$")
    market: str
    symbol: str = Field(min_length=1, max_length=30)
    data_type: str
    frequency: str
    start: date
    end: date
    adjustment: str = "qfq"
    required_fields: list[str] = Field(default_factory=lambda: ["date", "open", "high", "low", "close", "volume"])

    @model_validator(mode="after")
    def valid_period(self):
        if self.start > self.end:
            raise ValueError("开始日期不能晚于结束日期")
        if not self.required_fields or len(set(self.required_fields)) != len(self.required_fields):
            raise ValueError("必需字段不能为空或重复")
        if self.data_type == "OHLCV" and not {"date", "open", "high", "low", "close", "volume"}.issubset(self.required_fields):
            raise ValueError("OHLCV 需求必须包含日期、开高低收和成交量")
        if self.market == "A股" and not re.fullmatch(r"(?:sh|sz)\d{6}", self.symbol):
            raise ValueError("沪深 A 股标的须为 sh/sz 加六位代码")
        return self


class SemanticManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[2] = 2
    requirements: list[DataRequirement] = Field(min_length=1, max_length=20)
    notes: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def unique_ids(self):
        if len({item.id for item in self.requirements}) != len(self.requirements):
            raise ValueError("数据需求 ID 重复")
        return self


class McpResearchRequest(BaseModel):
    plan_id: str = Field(min_length=32, max_length=32)
    flow: Flow
    manifest: SemanticManifest
    code: str = Field(min_length=1, max_length=60000)
    title: str = Field(default="", max_length=120)
    initial_cash: float = Field(default=100000, gt=0)
    refresh_data: bool = False

    @model_validator(mode="after")
    def valid_code(self):
        ast.parse(self.code)
        return self


def execution_method(code: str) -> str:
    """Class strategies use the official MCP; run(datasets) uses isolated Python API."""
    tree = ast.parse(code)
    if any(isinstance(node, ast.FunctionDef) and node.name == "run" and node.args.args
           and node.args.args[0].arg == "datasets" for node in tree.body):
        return "隔离 Python API"
    return "AKQuant MCP"
