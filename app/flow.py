"""A flexible visual explanation of a strategy, without fixed indicator nodes."""

from pydantic import BaseModel, Field, model_validator


class Node(BaseModel):
    id: str = Field(min_length=1, max_length=40)
    label: str = Field(min_length=1, max_length=100)
    detail: str = Field(default="", max_length=300)


class Edge(BaseModel):
    source: str
    target: str
    label: str = Field(default="", max_length=60)


class Flow(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    summary: str = Field(min_length=1, max_length=1200)
    nodes: list[Node] = Field(min_length=2, max_length=24)
    edges: list[Edge] = Field(min_length=1, max_length=40)

    @model_validator(mode="after")
    def connected_ids(self):
        ids = [node.id for node in self.nodes]
        if len(set(ids)) != len(ids):
            raise ValueError("流程图节点 ID 重复")
        if any(edge.source not in ids or edge.target not in ids for edge in self.edges):
            raise ValueError("流程图连线引用了不存在的节点")
        return self
