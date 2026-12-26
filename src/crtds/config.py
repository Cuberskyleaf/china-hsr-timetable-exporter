# -*- coding: utf-8 -*-
"""Configuration paths are relative to the YAML file, never the executable."""
from pathlib import Path
from typing import Literal
import yaml
from pydantic import BaseModel, ConfigDict, Field


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    source_id: str = Field(min_length=1)
    source_version: str = Field(min_length=1)
    source_type: Literal["local"] = "local"
    usage_basis: str = Field(min_length=1)
    allow_archive: bool


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace: Path
    sources: dict[str, Source]
    mapping: dict = Field(default_factory=dict)
    analysis: dict = Field(default_factory=dict)
    gtfs: dict = Field(default_factory=dict)


def load_config(path: Path) -> Config:
    path = path.resolve()
    config = Config.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    config.workspace = (path.parent / config.workspace).resolve()
    return config
