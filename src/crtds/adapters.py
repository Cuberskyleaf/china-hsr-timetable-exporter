# -*- coding: utf-8 -*-
"""Source adapters return domain objects, never database commands."""
from typing import Protocol
from .models import Bundle


class Adapter(Protocol):
    def parse(self, content: bytes) -> Bundle: ...


class LocalJSONAdapter:
    def parse(self, content: bytes) -> Bundle:
        return Bundle.model_validate_json(content)
