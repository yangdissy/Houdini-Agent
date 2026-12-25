from unittest.mock import Mock, patch
import pytest

from tests.test_import_smoke import _install_thirdparty_stubs
_install_thirdparty_stubs()

from houdini_agent.core.harness_engine import GovernedToolExecutor, ToolPolicyDecision
from houdini_agent.utils import hom_chain, hom_checks, isolated_probe
from houdini_agent.utils.ai_client import AIClient, HOUDINI_TOOLS
from houdini_agent.utils.mcp import client
from houdini_agent.utils.tool_registry import ToolRegistry


@pytest.mark.parametrize("text,route", [
    ("调整一个节点的颜色", "native"), ("创建一个 box 和 null", "native"),
    ("创建 25 个节点", "native"), ("创建 26 个节点", "hom"),
    ("分别根据每个节点的不同输入设置颜色", "hom"), ("制作 HOM 工具", "hom"),
    ("递归修改子网络", "hom"), ("用独立测试场景验证 HOM", "probe"),
    ("Build a complete HDA", "hom"), ("临时场景试参", "probe")])
def test_selection(text, route):
    registry = ToolRegistry()
    registry.register_core_tools(HOUDINI_TOOLS)
    assert registry.hom_route(text) == route
    def selected(mode):
        return {t["function"]["name"] for t in registry.select_tools_for_request(text, mode=mode)}
    if route == "hom":
        assert {"execute_python", "inspect_node", "verify_network"} <= selected("agent")
    if route == "probe":
        assert "run_isolated_probe" in selected("agent")
    for mode in ("ask", "plan_planning"):
        assert not selected(mode).intersection({"execute_python", "run_isolated_probe"})


CHECK = {"node_path": "/obj/geo/box", "parm": "scale", "expected": 2}


@pytest.mark.parametrize("checks", [
    [], None, [CHECK] * 17, [dict(CHECK, node_path="../node")], [dict(CHECK, expected=True)],
    [dict(CHECK, expected=float("inf"))], [dict(CHECK, new_node="false")],
    [dict(CHECK, input_index=0)], [dict(CHECK, extra=True)], [dict(CHECK, parm="../v")],
    [dict(CHECK, node_path="/obj/../geo")], [dict(CHECK, source_path="/obj/source")]])
def test_invalid_checks_do_not_start_script(checks):
    mcp = object.__new__(client.HoudiniMCP)
    with patch.object(mcp, "execute_python") as execute:
        result = mcp._tool_execute_python(dict(code="pass", hom_checks=checks))
    assert result["execution_stage"] == "not_started"
    execute.assert_not_called()


def test_guard_and_numeric_readback_preserve_external_evidence():
    hou = Mock()
    node = hou.node.return_value
    node.type.return_value.name.return_value = "box"
    parm = node.parm.return_value
    parm.keyframes.return_value = []
    parm.rawValue.return_value = "3"
    mcp = object.__new__(client.HoudiniMCP)
    script = "result={'success':True}"
    with patch.object(client, "hou", hou), patch.object(mcp, "execute_python") as execute:
        execute.return_value = True, dict(execution_stage="completed", data={"success": True}, execution_time=0)
        collision = mcp._tool_execute_python(dict(code=script, hom_checks=[dict(CHECK, new_node=True)]))
        assert collision["execution_stage"] == "not_started"
        execute.assert_not_called()
        failure = mcp._tool_execute_python(dict(code=script, hom_checks=[CHECK]))
        assert not failure["success"] and failure["execution_stage"] == "verification"
        assert not failure["replay_safe"]
        ai = object.__new__(AIClient)
        assert "wrong_value" in ai._compress_tool_result("execute_python", failure)
        parm.rawValue.return_value = "2"
        success = mcp._tool_execute_python(dict(code=script, hom_checks=[CHECK]))
        assert success["verification"]["status"] == "verified"
        assert "host_verification" in ai._compress_tool_result("execute_python", success)
        parm.keyframes.return_value = [object()]
        assert hom_checks.readback(hou, [CHECK])["status"] == "mismatch"
        node.cook.assert_not_called()


@pytest.mark.parametrize("stage", ["execution", "result", "verification"])
def test_failed_script_needs_read_and_cannot_be_replayed_after_it(stage):
    policy = Mock()
    policy.decide.return_value = ToolPolicyDecision(action="allow")
    dispatch = Mock(side_effect=[dict(success=False, error="failed", execution_stage=stage),
                                 dict(success=True), dict(success=True)])
    state = set()
    failures = {}
    def run(name, **kwargs):
        owner = GovernedToolExecutor(policy, dispatch, partial_batches=state, execution_failures=failures,
                                     audit=lambda row: None)
        return owner.execute(name, kwargs, {"mode": "agent"})
    assert not run("execute_python", code="x = 1")["replay_safe"]
    assert run("execute_python", code="x=2")["error_code"] == "python_scene_recheck_required"
    assert run("inspect_node", node_path="/obj/geo")["success"]
    blocked = run("execute_python", code="x=1 # another attempt", timeout=60, hom_checks=[CHECK])
    assert blocked["error_code"] == "python_replay_blocked"
    assert run("execute_python", code="x=2")["success"]
    assert dispatch.call_count == 3


GRID = dict(kind="grid", name="source", parms=dict(rows=4, cols=8))


@pytest.mark.parametrize("invalid", [
    dict(code="print(1)"), dict(steps=[]), dict(steps=[GRID, GRID]),
    dict(steps=[dict(GRID, name="../existing")]), dict(steps=[dict(GRID, kind="file")]),
    dict(steps=[dict(GRID, parms=dict(rows=4.5, cols=8))]),
    dict(steps=[dict(GRID, parms=dict(rows=10000, cols=8))]),
    dict(steps=[GRID, dict(name="X", kind="xform", parms={"tx": "expr"})]),
    dict(steps=[GRID, dict(name="OUT", kind="null", parms={"path": 1})]),
    dict(target_points=True), dict(target_points=-1)])
def test_probe_is_not_an_arbitrary_code_or_file_runner(invalid):
    args = dict({"fixture": "hom_chain", "steps": [GRID]}, **invalid)
    with patch.object(isolated_probe, "IsolatedProcessRunner") as runner:
        assert isolated_probe.run_probe(args, lambda: False)["error"].startswith("Invalid")
        runner.assert_not_called()


def test_script_template_and_input_are_separate():
    hom_chain.validate(dict(fixture="hom_chain", steps=[GRID]))
    code = hom_chain.script()
    compile(code, "<hom_chain>", "exec")
    assert "inputs" in code and GRID["name"] not in code
    parent = Mock()
    parent.childTypeCategory.return_value.name.return_value = "Sop"
    parent.node.side_effect = [None, object()]
    with pytest.raises(ValueError):
        hom_chain.build_chain(parent, [GRID, {"name": "OUT", "kind": "null"}])
    parent.createNode.assert_not_called()


def test_route_preference_fits_budget_without_mutating_global_schema():
    from houdini_agent.core.agent_request_assembly import ToolExposureState
    registry = ToolRegistry()
    registry.register_core_tools(HOUDINI_TOOLS)
    original = registry.get_meta("execute_python").schema["function"]["description"]
    state = ToolExposureState(registry, HOUDINI_TOOLS, hom_route="hom", max_schema_tokens=5000)
    assert {"execute_python", "search_tool_contracts"} <= state.exposed_names()
    description = next(t["function"]["description"] for t in state.snapshot()
                       if t["function"]["name"] == "execute_python")
    assert "prefer one checked HOM script" in description
    assert registry.get_meta("execute_python").schema["function"]["description"] == original
    readonly = ToolExposureState(registry, HOUDINI_TOOLS, hom_route="hom", mode="ask")
    assert "execute_python" not in readonly.exposed_names()
