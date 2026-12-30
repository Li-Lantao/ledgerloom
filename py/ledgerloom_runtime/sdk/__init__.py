# -*- coding: utf-8 -*-
"""Public SDK for LedgerLoom extension packages (stable import surface)."""
from core.extension_api import (  # noqa: F401
    SPI_VERSION,
    AuthProvider,
    ExecutionPlan,
    Extension,
    ExtensionRequest,
    RuntimeContext,
)
from contracts import ExitCode, Fidelity, Result, State  # noqa: F401
from . import auth  # noqa: F401  (stable public auth facade: sdk.auth)

__all__ = [
    "AuthProvider", "ExitCode", "ExecutionPlan", "Fidelity",
    "Extension", "ExtensionRequest", "Result", "SPI_VERSION", "RuntimeContext", "State",
    "auth",
]
