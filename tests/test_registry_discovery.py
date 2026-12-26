"""Cold discovery, independent of user history or a live DCC."""
from unittest.mock import Mock

import pytest

from tests.test_import_smoke import _install_thirdparty_stubs

_install_thirdparty_stubs()
from houdini_agent.core.agent_request_assembly import ToolExposureState
from houdini_agent.utils.ai_client import HOUDINI_TOOLS
from houdini_agent.utils.tool_registry import ToolRegistry


@pytest.fixture
def registry():
    catalog = ToolRegistry()
    catalog.register_core_tools(HOUDINI_TOOLS)
    return catalog


# Fresh queries about the same asset can have unrelated targets.
QUERIES = [
    ("给我读一下场景快照", "get_scene_snapshot"),
    ("能不能拿到当前选中节点的详细信息", "read_selection"),
    ("如何提取几何摘要", "get_geometry_summary"),
    ("我需要获取包围盒尺寸", "get_geometry_summary"),
    ("想看上游依赖图", "analyze_top_dependencies"),
    ("我只想知道多帧求值风险", "inspect_frame_range_risk"),
    ("请帮我找出参数引用关系", "find_parameter_references"),
    ("列出几何体中的点属性", "get_geometry_points"),
    ("能否帮我核对粒子速度属性", "get_geometry_points"),
    ("看下图元属性", "get_geometry_primitives"),
    ("USD图层堆栈", "get_usd_layer_stack"),
    ("检查TOP工作项错误", "get_top_errors"),
    ("把PDG依赖图列出来", "analyze_top_dependencies"),
    ("请核对SOP的point属性", "get_geometry_points"),
    ("想知道LOP的prim信息", "get_usd_prim_info"),
    ("请不要删除节点，只读当前连线", "get_node_connections"),
    ("不要execute_python，看看点属性", "get_geometry_points"),
    ("不要修改参数，只查引用关系", "find_parameter_references"),
    ("不要执行cook，只查跨帧风险", "inspect_frame_range_risk"),
    ("without delete_node show node connections", "get_node_connections"),
    ("do not run execute_shell, check USD layer stack", "get_usd_layer_stack"),
]


@pytest.mark.parametrize("query,expected", QUERIES)
def test_domain_evidence_ranks_first(registry, query, expected):
    matches = registry.search_contracts(query, mode="agent", enabled_only=True, limit=3)
    assert matches and matches[0]["name"] == expected


def test_unseen_vocabulary_and_mode_filters(registry):
    name = "spectrometer"
    registry.register(name, {"function": {"name": name, "description": "量测光谱偏移曲线"}},
                      source="plugin", tags={"readonly"}, modes={"agent"})
    query = "能否量测光谱偏移情况"
    assert registry.search_contracts(query, limit=1)[0]["name"] == name
    for filters in (dict(mode="ask"), dict(tags={"network"})):
        assert name not in {c["name"] for c in registry.search_contracts(query, **filters)}
    assert not registry.search_contracts(query + "，排除 spectrometer")
    description = registry.get_meta(name).schema["function"]
    description["description"] = "测量材料应力"
    assert not registry.search_contracts(query)
    assert registry.search_contracts("材料应力")[0]["name"] == name
    query = "材料应力"
    registry.set_enabled(name, False)
    assert not registry.search_contracts(query, enabled_only=True)
    assert not registry.search_contracts("zzzzqqq")


def test_exclusions_keep_read_only_constraints_and_identifier_lists(registry):
    for qualifier in ("read-only", "read only", "readonly"):
        matches = registry.search_contracts(qualifier + " parameters, don't save")
        assert matches and all(not m["mutating"] and "readonly" in m["tags"] for m in matches)
    for separator in (", ", "，", "、", " and "):
        query = "查询场景节点，排除get_scene_snapshot" + separator + "read_selection"
        names = {m["name"] for m in registry.search_contracts(query, limit=100)}
        assert names and names.isdisjoint({"get_scene_snapshot", "read_selection"})
    matches = registry.search_contracts("不要用脚本查看节点错误")
    assert matches and "execute_python" not in {m["name"] for m in matches}


def test_negative_clauses_and_dependencies_cannot_restore_exclusions(registry):
    exposure = ToolExposureState(registry, [], use_web=False, supports_vision=False)
    assert not exposure.load("不要删除")["success"]
    exposure.load("create_node, without search_node_types", limit=1)
    assert "create_node" not in exposure.exposed_names()
    assert "search_node_types" not in exposure.exposed_names()
    for query, excluded in [
        ("不要删除节点，只读当前连线", "delete_node"),
        ("不要execute_python，看看点属性", "execute_python"),
        ("不要执行cook，只查跨帧风险", "cook_sample_frames"),
        ("check a USD layer, never execute_shell", "execute_shell"),
    ]:
        assert exposure.load(query, limit=2)["success"]
        assert excluded not in exposure.exposed_names()
    assert not exposure.load("execute_shell", mode="ask")["success"]


def test_discovery_is_not_authorization(registry):
    meta = registry.get_meta("execute_shell")
    handler = meta.handler = Mock()
    contract = registry.inspect_contract(meta.name)
    assert contract["requires_confirmation"] and contract["risk_level"] == "high"
    assert ToolExposureState(registry, []).load(meta.name, limit=1)["success"]
    handler.assert_not_called()
    assert registry.inspect_contract(meta.name) == contract
    assert not registry.authorize_dispatch(meta.name, "ask", "local")["allowed"]
    registry.set_enabled(meta.name, False)
    assert not registry.authorize_dispatch(meta.name, "agent", "local")["allowed"]


def test_intent_pattern_cache_respects_subclass_vocabulary(registry):
    class CustomRegistry(ToolRegistry):
        _INTENT_KEYWORDS = {"custom": ["customword"]}

    custom = CustomRegistry()
    assert custom.classify_intent("customword") == {"custom"}
    assert not registry.classify_intent("customword")
    custom._intent_patterns.clear()
    assert CustomRegistry().classify_intent("customword") == {"custom"}


def test_wiring_discovery_respects_negation_and_scope(registry):
    for text in ("给两个SOP拉条线", "把这两个节点接起来", "连一下这两个SOP", "不要新建节点，把 A 接到 B"):
        assert registry.search_contracts(text, limit=1)[0]["name"] == "connect_nodes"
        assert "connect_nodes" not in {c["name"] for c in registry.search_contracts(text, mode="ask")}

    for text in ("别给节点拉条线", "不要连接两个节点", "do not connect the nodes", "只查连线，别用 connect_nodes"):
        assert "connect_nodes" not in {c["name"] for c in registry.search_contracts(text)}
    assert "perf_stop_and_report" in {c["name"] for c in registry.search_contracts("停止性能分析")}


def test_generic_words_and_partial_english_matches_do_not_load_unrelated_tools(registry):
    exposure = ToolExposureState(registry, [])
    for query in ("查看明天的天气", "推荐一部电影", "给家人创建一份午餐食谱", "看看这个菜单的价格",
                  "帮我把相册里的照片整理好", "check my unread mail", "translate this text",
                  "what is the weather today", "show me a list of restaurants"):
        assert not registry.search_contracts(query), query
        assert not exposure.load(query)["success"]
    assert not exposure.exposed_names()
    for query, name in [("怎么保存工程", "save_hip"), ("搜索节点类型", "search_node_types"),
                        ("检查场景", "get_scene_snapshot"), ("给我列出几何点", "get_geometry_points")]:
        assert name in {c["name"] for c in registry.search_contracts(query, limit=3)}
