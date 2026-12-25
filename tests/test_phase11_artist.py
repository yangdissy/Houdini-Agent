from unittest.mock import Mock

import pytest
from tests.test_import_smoke import _install_thirdparty_stubs
_install_thirdparty_stubs()

from houdini_agent.core.agent_request_assembly import ToolExposureState
from houdini_agent.core.visual_acceptance import VisualAcceptance, capture_permission_for_request
from houdini_agent.utils.ai_client import HOUDINI_TOOLS
from houdini_agent.utils.artist_feedback import inspect_controls
from houdini_agent.utils.artist_intent import parse_feedback, is_artist_request
from houdini_agent.utils.tool_registry import ToolRegistry


@pytest.mark.parametrize("note,goal", [
    ("爆炸再有冲击力一点", "impact"), ("烟更厚重", "weight"),
    ("烟雾再浓一点，密度太低", "density"), ("水花不要那么碎", "detail"),
    ("高频扰动减弱", "detail"), ("再多一些翻卷", "roll"),
    ("增加规模感", "extent"), ("更有层次", "layers"),
    ("烟尘后半段消散太快", "decay"), ("碎片再慢一点", "timing"),
    ("more depth in the smoke", "layers"), ("make the explosion punchier", "impact"),
])
def test_artist_cues(note, goal):
    assert is_artist_request(note)
    assert goal in parse_feedback(note)["compare"]


def test_preserve_and_visual_change_are_separate():
    data = parse_feedback("帮我把这个爆炸的烟尘范围缩小 20%，但是不要影响火焰和碎片")
    change, = data["changes"]
    assert change["elements"] == ["smoke"]
    assert change["visual_amounts"] == ["缩小 20%"]
    assert change["visual_direction"] == "reduce"
    assert data["preserve"][0]["elements"] == ["flame", "debris"]
    assert set(data["compare"]) == {"extent"}
    data = parse_feedback("F30-48 烟更厚重，后半段不要那么碎，大形和节奏别变")
    assert data["time_cues"] == ["F30-48", "后半段"]
    assert set(data["compare"]) == {"weight", "detail"}
    assert set(data["preserve"][0]["goals"]) == {"shape", "timing"}
    assert parse_feedback("make smoke heavier without changing fire or debris")["preserve"][0]["elements"] == ["flame", "debris"]


def test_routing_and_permissions():
    name = "inspect_fx_controls"
    reg = ToolRegistry()
    reg.register_core_tools(HOUDINI_TOOLS)
    meta = reg.get_meta(name)
    assert not meta.mutating and not meta.cook_triggering and not meta.cook_before_read
    assert not meta.external_mcp_visible
    text = "烟更厚重，保持大形，不要截图"
    for mode in ["agent", "ask", "plan_planning", "plan_executing"]:
        schemas = reg.select_tools_for_request(text, mode=mode)
        state = ToolExposureState(reg, schemas, mode=mode, supports_vision=False,
                                  hom_route=reg.hom_route(text), max_schema_tokens=1800,
                                  capture_permission=capture_permission_for_request(True, text, mode))
        assert name in state.exposed_names()
        assert not set(state.exposed_names()).intersection({"visual_trial", "capture_viewport"})
    assert not any(s["function"]["name"] == name for s in reg.select_tools_for_request("提高文件读写速度"))
    assert reg.hom_route("用 HOM 检查烟雾") == "hom"
    assert VisualAcceptance(True, "增强冲击力").visual_goal


def named(name, **kwargs):
    item = Mock(**kwargs)
    item.name.return_value = name
    return item


class Node:
    def __init__(self, name, op="xform", inputs=None):
        self._name, self.op = name, op
        self.inputs = inputs or {}
        self.values = {}
        self.shared = self.bypass = self.locked = False

    def name(self):
        return self._name

    def path(self):
        return "/obj/g/" + self._name

    def type(self):
        return named(self.op, nameComponents=lambda: ("", "", self.op, ""), category=lambda: "sop")

    def isBypassed(self):
        return self.bypass

    def isHardLocked(self):
        return self.locked

    def isDisplayFlagSet(self):
        return True

    def isInsideLockedHDA(self):
        return False

    def inputConnections(self):
        return [Mock(inputIndex=lambda i=i: i, inputNode=lambda n=n: n) for i, n in self.inputs.items()]

    def outputs(self):
        return [1, 2] if self.shared else [1]

    def parms(self):
        return self.values.values()

    def parm(self, name):
        return self.values.get(name)

    def add(self, key, raw, animated=False, locked=False):
        p = named(key, rawValue=Mock(return_value=raw), keyframes=lambda: [1] if animated else [],
                 isLocked=lambda: locked, isDisabled=lambda: False)
        p.parmTemplate.return_value = Mock(label=lambda: key, type=lambda: named("Float"))
        self.values[key] = p
        return p


def analyze(node, note="烟尘范围缩小20%，不要影响火焰"):
    hou = Mock(selectedNodes=lambda: [node], frame=lambda: 18,
               objNodeTypeCategory=lambda: "obj", sopNodeTypeCategory=lambda: "sop")
    r = inspect_controls(hou, dict(feedback=note))
    assert r["success"], r
    return r["data"]


def test_unknown_and_protected_or_shared_controls():
    smoke, fire = Node("SMOKE1"), Node("fire_CTRL")
    smoke.add("scale", "1.0", locked=True)
    smoke.shared = True
    fire.add("scale", "2")
    out = Node("xform", inputs={0: Node("merge", "merge", {0: smoke, 1: fire})})
    out.add("scale", "1")
    data = analyze(out)
    control, = data["controls"]
    assert control["node"] == smoke.path()
    assert set(control["checks"]) == {"locked", "shared_output"}
    assert data["trace"][0]["excluded"] == "unverified_element"
    assert analyze(out, "烟尘范围缩小，烟尘别动")["controls"] == []


def test_only_follow_confirmed_input():
    upstream = Node("smoke")
    upstream.add("scale", "1")
    switch = Node("s", "switch", {0: Node("unused"), 3: upstream})
    switch.add("input", "3")
    assert [r["path"] for r in analyze(switch)["trace"]] == [switch.path(), upstream.path()]
    dynamic = switch.add("input", "$F", animated=True)
    assert analyze(switch)["trace"][0]["stop"] == "dynamic_switch"
    dynamic.rawValue.assert_not_called()
    dynamic.eval.assert_not_called()
    switch.add("input", "1")
    assert analyze(switch)["trace"][0]["stop"] == "missing_switch_input"
    switch.bypass = True
    assert analyze(switch)["trace"][0]["stop"] == "unknown_bypass"


@pytest.mark.parametrize("op,stop", [
    ("object_merge", "external_or_stored_source"), ("filecache", "unknown_cache_mode"),
    ("file", "disk_file"), ("switchif", "unsupported_switch"),
])
def test_barriers(op, stop):
    node = Node("smoke", op, {0: Node("source")})
    node.add("filemode", "read")
    data = analyze(node)
    assert len(data["trace"]) == 1 and data["trace"][0]["stop"] == stop
    assert data["controls"] == []


def test_bounded_and_no_expression_or_secret_in_report():
    n = Node("smoke")
    expr = n.add("scale", 'pythonexprs("SECRET")', animated=True)
    secret = n.add("token", "SECRET")
    data = analyze(n)
    assert "SECRET" not in str(data) and data["controls"][0]["checks"] == ["driven"]
    expr.eval.assert_not_called()
    secret.rawValue.assert_not_called()
    for i in range(70):
        n = Node("n%d" % i, "null", {0: n})
    data = analyze(n)
    assert len(data["trace"]) == 64 and "node_limit" in data["limitations"]


def test_ambiguous_target_retains_notes():
    hou = Mock(selectedNodes=lambda: [Node("a"), Node("b")])
    result = inspect_controls(hou, {"feedback": "烟更厚重，大形别变"})
    assert not result["success"] and "weight" in result["data"]["feedback"]["compare"]
    hou.node.assert_not_called()
    for args in [{}, {"feedback": " "}, {"feedback": "a" * 2001}, {"feedback": "ok", "node_path": "../bad"}]:
        assert not inspect_controls(hou, args)["success"]


def test_preserving_a_property_does_not_exclude_the_whole_element():
    smoke = Node("smoke")
    smoke.add("density", "0.8")
    smoke.add("scale", "1.2")
    report = analyze(smoke, "烟更厚，但烟的轮廓别变")
    control, = report["controls"]
    assert control["parm"] == "density"
    assert "verify_preserved_properties" in control["checks"]
    assert not analyze(smoke, "烟更厚，但烟的密度别变")["controls"]


def test_disabled_solver_module_is_not_presented_as_active():
    smoke = Node("smoke", "pyrosolver")
    smoke.add("enable_turbulence", "off")
    smoke.add("turbulence", "0.1")
    control, = analyze(smoke, "增加翻卷")["controls"]
    assert "verify_enable_toggle" in control["checks"]
