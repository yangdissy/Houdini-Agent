from unittest.mock import Mock

import pytest

from tests.test_import_smoke import _install_thirdparty_stubs
_install_thirdparty_stubs()

from houdini_agent.core.fx_stages import Stages
from houdini_agent.core.fx_quality import FXReview
from houdini_agent.core.fx_compare import compare, reference
from houdini_agent.core.visual_acceptance import VisualAcceptance, capture_permission_for_request
from houdini_agent.utils.ai_client import _fx_checkpoint
from houdini_agent.utils.fx_branch import expression
from houdini_agent.utils.fx_motion import choose_frames, preview
from houdini_agent.utils.fx_review import measure, review
from houdini_agent.utils.fx_direction import direction


def item(name, args=None, **result):
    return dict(tool_name=name, arguments=args or {}, result=dict(success=True, **result))


def test_motion_must_match_output_and_follow_last_edit():
    stages = Stages(None)
    edit = item("set_node_parameter", {"node_path": "/obj/a/particles"})
    history = [edit]
    proposal = [("create_node", {"type": "trail"})]
    for path in ["/obj/b/other", "/obj/a/particles"]:
        history.append(item("preview_fx_motion", {"node_paths": [path]}, _viewport_image="img",
                            data={"frames": [1, 2]}))
        stages.sync(history, lambda *a: True)
        assert stages.transition(history, proposal, "") == ("other" in path)
    history.append(edit)
    stages.sync(history, lambda *a: True)
    assert stages.transition(history, proposal, "")
    assert "换一种" in stages.advice
    assert not stages.transition(history, proposal, "")


def test_proxy_capture_and_permissions():
    path = "/obj/a/particles"
    history = [item("build_fx_branch", scene_changed=True, data={"node_path": path})]
    gate = VisualAcceptance(True, "制作粒子")
    assert gate.next_capture(history) == ("preview_fx_motion", {"node_paths": [path]})
    history.append(item("preview_fx_motion", {"node_paths": [path]}, _viewport_image="ok"))
    assert not gate.next_capture(history)
    for message in ["制作粒子，不要截图", "只截节点图"]:
        assert "preview_fx_motion" not in capture_permission_for_request(True, message, "agent").allowed_tools


def test_auto_select_after_safe_samples():
    path = "/obj/a/particles"
    history = [item("set_display_flag"), item("cook_sample_frames", {"node_path": path, "frames": [4, 6]})]
    gate = VisualAcceptance(True, "制作粒子")
    result = _fx_checkpoint(gate, history, [{"name": "create_node", "arguments": {"type": "glow"}}],
                            None, {"preview_fx_motion", "capture_viewport"}, 3, 5, lambda: False)
    assert result[0] == ("preview_fx_motion", {"node_paths": [path], "frames": [4, 6]})


def test_preflight_all_before_any_cook():
    client, hou = Mock(), Mock()
    low = {"risk_level": "low", "scan_complete": True}
    client.inspect_frame_range_risk.side_effect = [(True, low), (True, dict(low, scan_complete=False))]
    hou.node.return_value.type.return_value.category.return_value.name.return_value = "Sop"
    assert not preview(client, hou, {"node_paths": ["/a", "/b"], "frames": [1, 2]})["success"]
    hou.node.return_value.geometryAtFrame.assert_not_called()
    hou.setFrame.assert_not_called()
    hou.setUpdateMode.assert_not_called()
    assert choose_frames(hou, {"frame_range": [2, 10]}) == [2, 6, 10]
    for frames in [[1], [2, 1], [1, 1], [True, 2], [1, 2, 3, 4]]:
        with pytest.raises(ValueError):
            choose_frames(hou, {"frames": frames})


@pytest.mark.parametrize("text", ["pythonexprs(1)", "2**5", "1//2", "$FF", "1$F", "__import__('os')", "$F1"])
def test_expression_limits(text):
    with pytest.raises((ValueError, SyntaxError)):
        expression(text)
    assert expression("($F-1)*0.25") == "($F-1)*0.25"


def test_efficiency_once_and_uses_usage():
    fx = FXReview("制作粒子")
    repeated = [item("inspect_node", {"node_path": "/a"})]*3
    calls = [{"name": "inspect_node", "arguments": {"node_path": "/a"}}]
    assert "1200" in fx.efficiency(repeated, calls, {"total_tokens": 1200})
    assert not fx.efficiency(repeated, calls, {})


def test_velocity_field_curl_divergence_and_missing():
    geo = Mock()
    geo.intrinsicValue.return_value = 3
    components = []
    for i in range(3):
        p = Mock()
        p.activeVoxelCount.return_value = 216
        p.attribValue.return_value = "vel."+"xyz"[i]
        p.boundingBox.return_value.minvec.return_value = [0, 0, 0]
        p.boundingBox.return_value.maxvec.return_value = [6, 6, 6]
        p.sample.side_effect = lambda pos, j=i: (-pos[1], pos[0], 3*pos[2])[j]
        components.append(p)
    geo.prims.return_value = components
    data = measure(geo, "field_health")
    assert data["mean_abs_divergence"] == pytest.approx(3)
    assert data["mean_curl_magnitude"] == pytest.approx(2)
    geo.prims.return_value = components[:2]
    assert measure(geo, "field_health")["unavailable"]
    assert direction("Vellum 布料")["method"] == "vellum"
    assert direction("刚体破碎")["method"] == "rbd"


def test_diagnostic_does_not_clear_other_issues():
    gate = VisualAcceptance(True, "制作粒子")
    for mode, problem in [("particle_health", "anomaly"), ("field_health", "unavailable")]:
        rows = [{"frame": f, "fx": {problem: "bad"}} for f in [1, 2]]
        report = review(mode, rows, True)
        assert report["status"] != "no_flags_in_samples"
        gate.annotate("cook_sample_frames", {"success": True, "data": {"fx_review": report}}, [])
    assert "particle_health" in gate.fx.issue and "field_health" in gate.fx.issue


def test_reference_scope():
    assert not reference([{"role": "user", "content": [{"type": "image_url", "image_url":
                          {"url": "https://example.invalid/image.jpg"}}]}])
    assert not reference([{"role": "user", "content": [{"type": "image_url", "image_url":
                          {"url": "data:image/png;base64,invalid"}}]}, {"role": "user", "content": "continue"}])
    ref = {"coverage": .8, "width": .5, "alpha": .2, "pulse": .2}
    result = compare(ref, {"coverage": .2, "width": .5, "alpha": 1}, proxy=True)
    assert result["priority"] == "coverage"
    assert result["delta"] == {"coverage": -.6, "width": 0}
    assert not compare(ref, {})


def test_diagnostics_only_clear_the_rechecked_output():
    fx = FXReview("制作粒子")
    for path, clean in [("/obj/a", False), ("/obj/b", True), ("/obj/a", True)]:
        status = "no_flags_in_samples" if clean else "review_needed"
        fx.observe("cook_sample_frames", dict(success=True, data=dict(
            node_path=path, fx_review=dict(mode="particle_tracks", status=status))), 0)
        assert ("/obj/a" in fx.issue) == (not clean or path == "/obj/b")
    assert not fx.issue


def test_reference_trends_cannot_cancel_other_rows():
    fx = FXReview("制作粒子")
    fx.comparator.observe = Mock(return_value=[
        dict(priority="width", trend="farther"), dict(priority="width", trend="closer")])
    for rows in [["/obj/a front", "/obj/b front"], ["/obj/c front", "/obj/b front"]]:
        fx.observe("preview_fx_motion", dict(success=True, data=dict(rows=rows), _viewport_image="image"), 0)
    assert "/obj/a" in fx.issue and "/obj/c" in fx.issue and "/obj/b" not in fx.issue


@pytest.mark.parametrize("name,output,accepted", [
    ("preview_fx_versions", "/obj/other", False),
    ("preview_fx_versions", "/obj/particles", True),
    ("visual_trial", "/obj/other", False),
    ("visual_trial", "/obj/particles", True),
    ("preview_fx_motion", "/obj/other", False),
    ("preview_fx_motion", "/obj/particles", True),
])
def test_stage_uses_actual_rows_and_trial_frames(name, output, accepted):
    fx = FXReview("制作粒子")
    path = "/obj/particles"
    rows = [output + " front" if name == "preview_fx_motion" else output]
    payload = ({"trial": dict(node_path=output, frames=[1, 2]), "restore_succeeded": True}
               if name == "visual_trial" else {"data": dict(rows=rows, frames=[1, 2])})
    history = [item("set_node_parameter", {"node_path": path}),
               item(name, {"node_paths": [path]}, _viewport_image="image", **payload)]
    action = fx.next_step(history, [{"name": "create_node", "arguments": {"node_type": "trail"}}])
    assert action == (None if accepted else "redirect")


def test_detail_frames_do_not_validate_unseen_motion():
    fx = FXReview("制作粒子")
    history = [item("set_node_parameter", {"node_path": "/obj/particles"}),
               item("set_node_parameter", {"node_path": "/obj/trails"}),
               item("preview_fx_motion", {"node_paths": ["/obj/trails"]},
                    data=dict(frames=[1, 2]), _viewport_image="image")]
    assert fx.next_step(history, [{"name": "create_node", "arguments": {"node_type": "glow"}}]) == "redirect"


def test_worker_documentation_dispatch_does_not_touch_hom(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from houdini_agent.utils.mcp import client as mcp
    from houdini_agent.utils.tool_registry import ToolRegistry
    from houdini_agent.utils.ai_client import HOUDINI_TOOLS
    from houdini_agent import skills

    class NoHOM:
        def __getattr__(self, key):
            pytest.fail("Worker touched HOM " + key)

    registry = ToolRegistry()
    registry.register_core_tools(HOUDINI_TOOLS)
    monkeypatch.setattr("houdini_agent.utils.tool_registry.get_tool_registry", lambda: registry)
    monkeypatch.setattr(mcp, "hou", NoHOM())
    monkeypatch.setattr(skills, "is_hou_free_skill", lambda name: name == "explain_houdini_error")
    client = object.__new__(mcp.HoudiniMCP)
    handler = Mock(return_value={"success": True})
    monkeypatch.setattr(client, "_tool_run_skill", handler)
    with ThreadPoolExecutor(max_workers=1) as worker:
        for skill, allowed in [("explain_houdini_error", True), ("analyze_groups", False)]:
            result = worker.submit(client.execute_tool, "run_skill", {"skill_name": skill}).result()
            assert result["success"] is allowed, result
    handler.assert_called_once()
