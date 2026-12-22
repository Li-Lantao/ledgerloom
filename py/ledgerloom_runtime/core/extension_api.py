# -*- coding: utf-8 -*-
"""Stable Extension SPI (implemented by optional extension packages).

The core never imports an extension to read its metadata.  Extension packages
ship ``extension.json`` and expose one factory through the
``ledgerloom.extensions`` entry-point group.  The factory returns an object
implementing ``Extension``.

Keep this module free of platform names and optional third-party imports.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


SPI_VERSION = "1"


@dataclass(frozen=True)
class ExtensionRequest:
    """Parsed invocation handed to plan()/execute()."""

    family: str
    command: str
    args: Any
    argv: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExecutionPlan:
    """Core-visible execution metadata; returned by Extension.plan()."""

    command_id: str
    risk: str = "unknown"
    resource_class: str = "local"
    needs: dict[str, int] = field(default_factory=dict)
    cost: int = 1
    requires_confirmation: bool = False
    write_guard: str = ""
    pool_target: str = ""


@dataclass
class RuntimeContext:
    """Handles supplied by the core; extensions must not re-implement governance."""

    extension_id: str
    family: str
    workspace: str = ""
    evidence_dir: str = ""


class Extension:
    """Extension SPI.

    ``parse`` performs local argument parsing only.  ``plan`` must be
    side-effect free.  ``execute`` performs the action and returns a process
    exit code (or a contracts.Result); the core owns admission, quota,
    telemetry and call indexing.
    """

    id: str = ""
    spi_version: str = SPI_VERSION

    def parse(self, family: str, argv: list[str]) -> ExtensionRequest:
        raise NotImplementedError

    def plan(self, request: ExtensionRequest) -> ExecutionPlan:
        raise NotImplementedError

    def execute(self, request: ExtensionRequest, ctx: RuntimeContext):
        raise NotImplementedError


class AuthProvider:
    """Optional authentication SPI registered by an extension package."""

    id: str = ""

    def default_site(self) -> str:
        return ""

    def sites(self) -> set[str]:
        return set()

    def cookie_header(self, site: str = "") -> str:
        return ""

    def open_browser_session(self, auth_spec: dict, options):
        """Return a context manager yielding a BrowserSession, or None."""
        return None

    def apply_context(self, context, auth_spec: dict) -> None:
        return None

    def ensure_page(self, ps):
        """Optionally ensure login before page actions; None means not handled."""
        return None
