#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class TableData:
    headers: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)
    pager: dict[str, Any] = field(default_factory=dict)
    inputs: list[dict[str, Any]] = field(default_factory=list)
    title: str = ""
    url: str = ""

    def to_dict(self):
        return {
            "headers": self.headers,
            "rows": self.rows,
            "pager": self.pager,
            "inputs": self.inputs,
            "title": self.title,
            "url": self.url,
        }
