"""Synthetic initial selection and schema budgets, with no provider or host."""
import math

import pytest

from tests.test_context_routing import (
    TokenOptimizer, ToolExposureState, _tool_names, build_context, finalize_context_request, selection,
)
from houdini_agent.utils.token_optimizer import _get_encoding
from houdini_agent.utils.tool_registry import ToolRegistry


# Synthetic turn pairs. The old task has an affirmative assistant reply.
CORRECTIONS = [
    ("整理节点布局", "继续，间距改成 3", "layout_nodes", "set_node_parameter upsert_spare_parameter"),
    ("设置粒子数量参数", "还是按刚才的来，数值换成 80", "set_node_parameter", "layout_nodes"),
    ("创建自定义参数", "接着做，不过名字换为 glow", "upsert_spare_parameter", "rename_node"),
    ("把这两节点连接起来", "继续，只是目标换成 /obj/out2", "connect_nodes", "set_node_parameter"),
    ("整理分组", "继续，先别移动节点", "create_network_box", "set_node_position layout_nodes"),
    ("整理布局并保存工程", "继续整理，不要保存", "layout_nodes", "save_hip"),
    ("创建节点并连线", "按之前的方案做，先别接线", "create_node", "connect_nodes"),
    ("调整参数", "继续，不过这次只查看 USD 图层", "get_usd_layer_stack", "set_node_parameter"),
    ("创建节点", "继续改为检查网络报错", "check_errors", "create_node upsert_spare_parameter"),
    ("删除节点", "继续，只是目标改成 /obj/a", "search_tool_contracts", "delete_node set_node_parameter"),
]
SCOPES = [
    ("不要删除，给它改名", "rename_node", "delete_node"),
    ("不要改名，只删除这个空节点", "delete_node", "rename_node"),
    ("先别保存工程，检查错误", "check_errors", "save_hip undo_redo"),
    ("不要执行 Python，只检查输出端口", "get_node_connections", "execute_python execute_shell connect_nodes"),
    ("只查看参数，不要调整参数值", "get_parameter_schema", "set_node_parameter batch_set_parameters"),
    ("别接线，先创建两个节点", "create_nodes_batch", "connect_nodes"),
    ("创建节点但不连接", "create_node", "connect_nodes"),
    ("不要写入，仅查看节点布局", "preview_layout_nodes", "layout_nodes set_node_position create_network_box"),
    ("不要连根线，检查节点之间的连接", "get_node_connections", "connect_nodes"),
    ("不要用脚本，创建自定义参数", "upsert_spare_parameter", "execute_python"),
    ("不要修改参数，继续整理布局", "layout_nodes", "set_node_parameter"),
    ("不要用 delete_node 或 save_hip，检查网络", "inspect_node", "delete_node save_hip"),
    ("do not delete nodes, rename this node", "rename_node", "delete_node"),
    ("不要再创建节点了，刚才又失败了", "check_errors", "create_node"),
]

MORE_VARIANTS = [
    ("调整节点布局", "不对，间距改为 0.12，其余照旧", "layout_nodes", "set_node_parameter"),
    ("设置粒子参数", "接着，值换成 0.06", "set_node_parameter", "create_network_box"),
    ("整理布局并保存场景", "接着做，但不用保存了", "layout_nodes", "save_hip"),
    ("设置参数", "继续，目标改到 /obj/box1", "set_node_parameter", "delete_node"),
    ("整理布局", "改为检查错误，别调整了", "check_errors", "layout_nodes upsert_spare_parameter"),
    ("调整参数", "不是改参数，而是查看文档", "get_houdini_node_doc", "set_node_parameter"),
    ("整理布局", "继续，别改参数，试着查询图层", "get_usd_layer_stack", "layout_nodes set_node_parameter"),
    ("检查网络", "不要保存工程，创建一个新节点", "create_node", "save_hip"),
    ("检查网络", "只查看相机参数，然后创建节点", "create_node", "set_viewport_camera set_node_parameter"),
    ("创建节点", "别删，先重命名，再看连接", "rename_node", "delete_node"),
    ("整理布局", "不要连接节点，检查错误和参数", "get_parameter_schema", "connect_nodes set_node_parameter"),
    ("设置参数", "刚才没生效，不用重做了", "check_errors", "undo_redo set_node_parameter"),
]


# Reviewed separately after the first two development groups.
EXTRA = [
    ("创建参数界面", "接着，名称换成 speed_max", "upsert_spare_parameter", "rename_node"),
    ("调整布局", "好的，继续，但请别改参数", "layout_nodes", "set_node_parameter"),
    ("连接输出", "更正，目标改到 /obj/geo2/OUT", "connect_nodes", "set_node_parameter"),
    ("设置自定义参数", "还是按刚才的建议做，值调到 4.5", "upsert_spare_parameter", "set_viewport_camera"),
    ("创建节点", "上一件算了，先看一下错误", "check_errors", "create_node"),
    ("查看图层", "继续，这次整理节点布局", "layout_nodes", "get_usd_layer_stack"),
    ("我要调整相机", "先不要设置相机，查看当前连接", "get_node_connections", "set_viewport_camera connect_nodes"),
    ("保存工程", "别改名，删除选中的节点", "delete_node", "rename_node save_hip"),
    ("整理布局", "只看参数模板，不用运行脚本", "get_parameter_schema", "upsert_spare_parameter execute_python"),
    ("检查节点", "先创建一个新节点，禁止接线", "create_node", "connect_nodes"),
    ("设一下参数", "不要写入，检查节点的参数", "inspect_node", "set_node_parameter batch_set_parameters"),
    ("删除临时节点", "继续，数量改成 7", "search_tool_contracts", "delete_node set_node_parameter"),
]


def misses(cases):
    for previous, current, required, excluded in cases:
        history = [previous, "可以"] if previous else []
        names = _tool_names(selection(history, current))
        errors = (set(required.split()) - names) | (set(excluded.split()) & names)
        if errors:
            yield current, sorted(errors)


def test_scoped_corrections_and_exclusions():
    assert not list(misses(CORRECTIONS))
    assert not list(misses([("", *row) for row in SCOPES]))
    assert not list(misses(MORE_VARIANTS))
    assert not list(misses(EXTRA))


def test_followup_keeps_recent_restrictions_and_stops_at_topic_change():
    history = ["创建节点并连接", "可以", "继续，先不要连接", "收到"]
    names = _tool_names(selection(history, "继续"))
    assert "create_node" in names and "connect_nodes" not in names
    topic = "换个任务，创建节点并连接"
    assert "connect_nodes" in _tool_names(selection(history, topic))
    for reply in ("你指哪个？", "已完成", "失败，请确认", ""):
        names = _tool_names(selection(["整理布局", reply], "更正，间距改成 8"))
        assert not names.intersection({"layout_nodes", "set_node_parameter"})
    assert "layout_nodes" in _tool_names(selection(["整理布局", "好"], "更正，间距改成 8"))
    for current in ("不要继续", "不用了", "取消，先查看参数", "换个场景继续"):
        assert "layout_nodes" not in _tool_names(selection(["整理布局", "好"], current))
    for current in ("继续，先别改动场景", "继续，不要执行", "接着看，不做任何改动"):
        assert "set_node_parameter" not in _tool_names(selection(["调整参数", "好"], current))


def test_fixed_schema_budget_keeps_required_dependencies_or_refuses():
    # Use a known count under both project estimation and cl100k_base.
    registry = ToolRegistry()
    required = registry._expand_tool_dependencies({"connect_nodes", "search_tool_contracts"})
    optional = "get_usd_layer_stack"
    schemas = [dict(type="function", function=dict(name=name, parameters={}, description="word"))
               for name in sorted(required) + [optional]]
    count = TokenOptimizer().calculate_message_tokens
    size = 10781 - count([], schemas[:-1]) - 30
    if _get_encoding("") is None:
        description = "x" * math.ceil(size * 3.8)
    else:
        description = " ".join(["word"] * size)
    schemas[-1]["function"]["description"] = description
    registry.register_core_tools(schemas)
    assert count([], schemas) == 10781
    # Final assembly cannot decide which tool the caller considers optional.
    raw = finalize_context_request(build_context([], [], []), schemas, [], True, False, 10000, count, None)
    assert not raw.budget_result.within_budget and raw.tools == schemas
    assert raw.budget_result.final_tokens == count(raw.messages, schemas)
    exposure = ToolExposureState(registry, schemas, required_tools=["connect_nodes"], max_schema_tokens=10000)
    assert exposure.exposed_names() == required
    assert count([], exposure.snapshot()) <= 10000
    assert exposure.load(optional, limit=1)["error_code"] == "tool_schema_budget"
    assert exposure.exposed_names() == required
    with pytest.raises(ValueError, match="minimum.*budget"):
        ToolExposureState(registry, schemas, required_tools=[optional], max_schema_tokens=10000)
    with pytest.raises(ValueError, match="unavailable"):
        ToolExposureState(registry, schemas, mode="ask", required_tools=["connect_nodes"])
