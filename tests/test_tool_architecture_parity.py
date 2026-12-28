"""Offline behavior snapshots. Run this file against both trees and compare stdout as bytes."""
import json
from dataclasses import asdict
from itertools import product

from houdini_agent.core.harness_engine import ToolArgumentValidator
from houdini_agent.core.streaming_tool_executor import StreamingToolExecutor
from houdini_agent.utils import scoped_validation
from houdini_agent.utils.mcp import scoped_validation as legacy
from houdini_agent.utils.tool_registry import ToolRegistry
from houdini_agent.utils.tool_schemas import core_tool_schemas


def _validate(api, fault, restore_failure):
    events = []
    mode = "manual"

    def read():
        events.append(("read", mode))
        if fault == "read" and len(events) == 1:
            raise RuntimeError("cannot read")
        return mode

    def write(value):
        nonlocal mode
        events.append(("write", value))
        if value == "manual" and restore_failure:
            raise RuntimeError("cannot restore")
        if fault != "ignored":
            mode = value

    def inspect():
        events.append(("inspect", mode))
        if fault == "throw":
            raise ValueError("cook failed")
        return api.ScopedValidationOperationResult(
            success=not fault, payload={"n": 2}, health="healthy",
            cook_succeeded=True, read_succeeded=True,
            validation_blocked=fault == "blocked", block_reason="heavy" if fault == "blocked" else "",
        )

    transaction = api.ScopedValidationTransaction(read, write, lambda: None if fault == "unavailable" else "auto")
    return transaction.run("/obj/synthetic", inspect), events, mode


def _transactions(api):
    faults = ("", "read", "ignored", "unavailable", "throw", "blocked", "failed")
    return [_validate(api, fault, restore) for fault, restore in product(faults, (False, True))]


def test_legacy_transactions_preserve_mode_event_order_and_errors():
    assert _transactions(legacy) == _transactions(scoped_validation)
    assert legacy.ScopedValidationOperationResult.__module__ == legacy.__name__
    assert legacy.ScopedValidationTransaction.__module__ == legacy.__name__


def test_legacy_batch_and_dedup_profiles_are_independent():
    executor = StreamingToolExecutor(None, None, None)
    assert executor._runtime_batch_readonly_tools == executor._runtime_dedup_tools
    executor._runtime_batch_readonly_tools.clear()
    assert "inspect_node" in executor._runtime_dedup_tools
    assert "inspect_node" in StreamingToolExecutor(None, None, None)._runtime_batch_readonly_tools


def test_required_order_with_optional_fields_and_reserved_names():
    params = {t["function"]["name"]: t["function"]["parameters"] for t in core_tool_schemas()}
    assert params["set_node_parameter"]["required"] == ["node_path", "param_name", "value"]
    assert params["create_named_null"]["required"] == ["name"]
    assert params["semantic_search_nodes"]["required"] == ["description"]
    assert params["visual_trial"]["required"] == ["node_path", "frames", "goal"]
    assert params["build_fx_study"]["required"] == []


def snapshot():
    registry = ToolRegistry()
    schemas = core_tool_schemas()
    registry.register_core_tools(schemas)
    validator = ToolArgumentValidator(registry.get_meta)
    names = [s["function"]["name"] for s in schemas]
    contracts = [registry.inspect_contract(name) for name in names]
    checks = []
    for name in names + ["missing"]:
        for args in ({}, {"node_path": "  /obj/geo  "}, {"node_path": "../outside"}):
            checks.append(asdict(validator.validate(name, args)))
    decisions = []
    for enabled in (True, False):
        for name in names + ["missing"]:
            registry.set_enabled(name, enabled)
            for mode, runtime in product(("ask", "agent", "plan_planning", "plan_executing"), ("local", "houdini")):
                result = registry.authorize_dispatch(name, mode, runtime)
                decisions.append((result["allowed"], result.get("error")))
    return {
        "contracts": contracts, "validation": checks, "dispatch": decisions,
        "batch": sorted(StreamingToolExecutor._LEGACY_BATCH_READONLY),
        "dedup": sorted(StreamingToolExecutor._LEGACY_DEDUP_TOOLS),
        "transactions": _transactions(legacy),
    }


if __name__ == "__main__":
    print(json.dumps(snapshot(), ensure_ascii=False, separators=(",", ":")))
