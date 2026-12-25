import json
from unittest.mock import Mock, patch

import pytest
from tests.test_import_smoke import _install_thirdparty_stubs
_install_thirdparty_stubs()

from houdini_agent.utils.fx_direction import direction, guidance
from houdini_agent.utils.fx_review import measure, review
from houdini_agent.core.fx_quality import FXReview, evaluate
from houdini_agent.core.visual_acceptance import VisualAcceptance, capture_permission_for_request
from houdini_agent.utils.ai_client import HOUDINI_TOOLS, _fx_checkpoint
from houdini_agent.utils.tool_registry import ToolRegistry
from houdini_agent.core.agent_request_assembly import ToolExposureState, AgentRequest
from houdini_agent.core.agent_execution import execute_agent_request, ExecutionEvents
from houdini_agent.core.streaming_tool_executor import StreamingToolExecutor

SHIELD = "这个CACHE_WRITE_PARTICLES制作得很好，继续制作这个粒子护盾，用pop或者flip去解算粒子，是3维的效果"
POLISH = [{"name": "create_node", "arguments": {"parent_path": "/out", "node_type": "opengl"}}]
DARK = dict(black_fraction=1, clipped_fraction=0, median_rgb=[0]*3, rgb_range_p01_p99=0)
HEALTHY = dict(black_fraction=.25, clipped_fraction=.01, median_rgb=[28, 47, 72], rgb_range_p01_p99=228)


@pytest.mark.parametrize("text,route", [
    (SHIELD, "pop"), ("粒子护盾只做SOP，不要解算", "sop"), ("用FLIP解算护盾", "flip"),
    ("不要用FLIP，做三维粒子护盾", "pop"), ("粒子要形成液面和表面张力", "flip"),
    ("制作有翻卷的烟雾", "pyro"), ("water particles with liquid surface", "flip"),
    ("制作粒子，禁止POP", "sop"), ("重排节点", None), ("flipbook settings", None)])
def test_routes(text, route):
    assert (direction(text) or {}).get("method") == route


def test_cache_shield_route_and_mode_permissions():
    plan = guidance(SHIELD)
    assert "Preserve the approved cache" in plan and "tangential" in plan
    assert "particle_tracks" in plan and "procedural study cannot satisfy" in plan
    assert not guidance("整理一个网络")
    reg = ToolRegistry()
    reg.register_core_tools(HOUDINI_TOOLS)
    for mode in ("agent", "ask", "plan_planning"):
        tools = reg.select_tools_for_request(SHIELD, mode)
        names = {t["function"]["name"] for t in tools}
        assert "inspect_fx_controls" in names
        if mode == "agent":
            assert {"cook_sample_frames", "execute_python", "inspect_frame_range_risk"} <= names
        else:
            assert "cook_sample_frames" not in names
        exposure = ToolExposureState(reg, tools, mode=mode, hom_route=reg.hom_route(SHIELD),
                                     capture_permission=capture_permission_for_request(False, SHIELD, mode))
        assert "capture_viewport" not in exposure.exposed_names()


def geo(ids, positions):
    node = Mock()
    node.intrinsicValue.return_value = len(ids)
    attr = Mock()
    attr.size.return_value = 1
    attr.dataType.return_value.name.return_value = "Int"
    node.findPointAttrib.side_effect = lambda a: attr if a == "id" else None
    node.pointIntAttribValues.return_value = ids
    node.pointFloatAttribValues.return_value = positions
    return node


@pytest.mark.parametrize("ids,positions,expected", [
    ([1, 1], [0]*6, "duplicate_particle_ids"), ([2, 3], [0]*6, "low_id_overlap"),
    ([1, 0], [1, 0, 0, 0, 0, 0], "stationary_or_stale_sample"),
    ([1, 0], [1, 1, 0, 0, 1, 0], None)])
def test_particle_id_join_and_bounded_receipt(ids, positions, expected):
    a = geo([0, 1], [0, 0, 0, 1, 0, 0])
    b = geo(ids, positions)
    rows = [dict(frame=i, fx=measure(g, "particle_tracks")) for i, g in enumerate((a, b))]
    data = review("particle_tracks", rows, True)
    assert all("_tracks" not in r["fx"] for r in rows)
    json.dumps(data, allow_nan=False)
    if expected:
        assert data["findings"][0]["reason"] == expected
    else:
        assert data["status"] == "no_flags_in_samples"
        assert data["track_pairs"][0]["step_p99"] == 1


def test_unknown_is_not_a_pass():
    missing = geo([1], [0, 0, 0])
    missing.findPointAttrib.side_effect = lambda _: None
    assert measure(missing, "particle_tracks")["unavailable"] == "missing_integer_id"
    large = geo(range(500001), [])
    assert "unavailable" in measure(large, "particle_tracks")
    large.pointIntAttribValues.assert_not_called()
    bad = geo([1], [1, float("inf"), 3])
    assert "unavailable" in measure(bad, "particle_tracks")


def test_halo_and_reference():
    halo = dict(HEALTHY, median_rgb=[8, 33, 152], rgb_range_p10_p90=3)
    assert set(evaluate(halo, "manual_unknown", True)) == {
        "flat_background", "unverified_update", "check_blue_coverage"}
    assert evaluate(HEALTHY, "not_checked", True) == []


def event(name, **result):
    return dict(tool_name=name, arguments={}, result=dict(success=True, **result))


def test_guard_respects_budgets_permissions_and_explicit_captures():
    def probe(gate, history, calls=POLISH, budget=5, stop=False):
        return _fx_checkpoint(gate, history, calls, None, {"capture_viewport"}, 3, budget, lambda: stop)
    history = [event("set_display_flag")]
    assert probe(VisualAcceptance(True, SHIELD, []), history) == (None, None)
    assert probe(VisualAcceptance(False, SHIELD), history) == (None, None)
    assert probe(VisualAcceptance(True, "整理节点"), history) == (None, None)
    assert probe(VisualAcceptance(True, SHIELD), history, budget=1) == (None, None)
    assert probe(VisualAcceptance(True, SHIELD), history, stop=True) == (None, None)
    assert probe(VisualAcceptance(True, SHIELD), history, [{"name": "capture_viewport"}]) == (None, None)
    gate = VisualAcceptance(True, SHIELD)
    assert probe(gate, history) == (("capture_viewport", {}), None)
    assert probe(gate, history) == (None, None)
    assert probe(gate, [event("set_node_parameter")]*8, [{"name": "connect_nodes"}])[0]


def test_independent_issues_and_no_silent_clear():
    gate = VisualAcceptance(True, SHIELD)
    gate.annotate("cook_sample_frames", dict(success=True, data={"fx_review": {
        "mode": "particle_tracks", "status": "review_needed"}}), [])
    bad = dict(success=True, _viewport_image="aW1n", fx_freshness="manual_unknown")
    with patch("houdini_agent.core.fx_quality.pixel_signals", return_value=HEALTHY):
        gate.annotate("capture_viewport", bad, [])
        assert "画面" in gate.fx.issue and "粒子 ID" in gate.fx.issue
        gate.annotate("capture_viewport", dict(success=True, _viewport_image="aW1n"), [])
        assert "画面" not in gate.fx.issue and "粒子 ID" in gate.fx.issue
        assert gate.notice([])


@pytest.mark.parametrize("native", [True, False])
def test_live_round_redirects_before_polish_and_rechecks(native):
    from tests.test_ai_client_thinking import AIClientThinkingHintTest
    done = {"type": "done", "finish_reason": "stop"}

    def call(name, args):
        if native:
            return [{"type": "tool_call", "tool_call": {"type": "function", "function": {
                "name": name, "arguments": json.dumps(args)}}}, done]
        return [{"type": "content", "content": "```json\n"+json.dumps({"tool": name, "args": args})+"\n```"}, done]

    path = "/obj/fx/OUT"
    polish = call("create_node", {"parent_path": "/out", "node_type": "opengl"})
    client = AIClientThinkingHintTest._loop_client([
        call("set_display_flag", {"node_path": path}), polish, polish,
        call("set_node_parameter", {"node_path": path, "param_name": "width", "value": .04}),
        call("capture_viewport", {}), [{"type": "content", "content": "Checked."}, done],
        [{"type": "content", "content": "Rechecked."}, done]])
    client._supports_function_calling = Mock(return_value=native)
    handler = Mock(side_effect=lambda n, a: {"success": True, "result": "ok", **(
        {"_viewport_image": "aW1n", "fingerprint": {"frame": 42}} if n=="capture_viewport" else {})})
    client._get_streaming_tool_executor.return_value = StreamingToolExecutor(handler, None, None)
    reg = ToolRegistry()
    schemas = [{"type": "function", "function": {"name": n, "description": n, "parameters": {}}}
               for n in ("set_display_flag", "create_node", "capture_viewport", "set_node_parameter")]
    reg.register_core_tools(schemas)
    records = []
    exposure = ToolExposureState(reg, schemas, record_event=records.append)
    sink = Mock()
    with patch("houdini_agent.core.fx_quality.pixel_signals", side_effect=[DARK, HEALTHY]):
        result = execute_agent_request(client, AgentRequest([{"role": "user", "content": SHIELD}], schemas, None),
            mode="agent", model="m", provider="p", enable_thinking=False, supports_vision=True,
            context_limit=16000, tool_exposure=exposure, plan_resume=None, initial_actual_tokens=0,
            run_limits={"max_iterations": 8, "max_tool_calls": 10}, state_context="", user_message=SHIELD,
            events=ExecutionEvents(sink.generating, sink.content, sink.thinking, sink.tool_call,
                                   sink.tool_result, sink.delta, sink.iteration, sink.compacted))
    assert result["ok"], result
    assert [c.args[0] for c in handler.call_args_list] == [
        "set_display_flag", "capture_viewport", "set_node_parameter", "capture_viewport"]
    assert "FX review" in str(client.chat_stream.call_args_list[-1].kwargs["messages"])
    events = [r for r in records if r["event_type"] == "fx_review"]
    assert any(r["action"] == "stage" for r in events)
    assert [r["action"] for r in events if r["action"] != "stage"] == ["direction", "checkpoint", "image", "redirect", "image"]
    assert "aW1n" not in str(events) and SHIELD not in str(events)


def test_export_uses_session_events_and_omits_pixels(tmp_path):
    from houdini_agent.core.diagnostics_mixin import DiagnosticsMixin
    tab = object.__new__(DiagnosticsMixin)
    tab._cache_dir = tmp_path
    tab._plan_mode = tab._agent_mode = False
    tab._session_id = "abc123"
    path = tab._get_session_diagnostics_jsonl_path("abc123")
    path.write_text("\n".join(json.dumps(dict(event_type="fx_review", action="redirect",
                      index=i, _viewport_image="secret-img", arguments="secret-path"))
                               for i in range(105)), encoding="utf8")
    fx = tab._build_diagnostics_payload()["fx_review"]
    assert fx["event_counts"] == {"redirect": 105}
    assert len(fx["events"]) == 100 and fx["events"][0]["index"] == 5
    assert "secret" not in str(fx)
