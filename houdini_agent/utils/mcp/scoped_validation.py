# -*- coding: utf-8 -*-
"""Transactional update-mode handling for scoped Houdini validation."""

from dataclasses import dataclass
from typing import Any, Callable, Dict

from ..scoped_validation import ScopedValidationTransaction as _Transaction


@dataclass
class ScopedValidationOperationResult:
    success: bool
    payload: Any = None
    health: str = "unknown"
    cook_succeeded: bool = False
    read_succeeded: bool = False
    validation_blocked: bool = False
    block_reason: str = ""
    error: str = ""


class ScopedValidationTransaction(_Transaction):
    """Keep the legacy module, result type and callback signature for existing callers."""

    def run(self, target: str, operation: Callable[[], ScopedValidationOperationResult]) -> Dict[str, Any]:
        return super().run(target, operation)
