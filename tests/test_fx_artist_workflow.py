from unittest.mock import Mock, patch
import pytest

from tests.test_import_smoke import _install_thirdparty_stubs
_install_thirdparty_stubs()

from houdini_agent.core.agent_request_assembly import ToolExposureState
from houdini_agent.core.harness_engine import HarnessToolPolicyEngine
from houdini_agent.core.visual_acceptance import VisualAcceptance, capture_permission_for_request
from houdini_agent.utils.ai_client import HOUDINI_TOOLS
from houdini_agent.utils.artist_intent import parse_feedback
from houdini_agent.utils.fx_design import build, _designs, current_design
from houdini_agent.utils.fx_preview import preview
from houdini_agent.utils.fx_reference import sample, WIDTH, HEIGHT
from houdini_agent.utils.fx_revision import _validate, revise
from houdini_agent.utils.tool_registry import ToolRegistry

TOOLS = {"build_fx_study", "preview_fx_versions", "revise_fx_layer"}
PATHS = ["/obj/FX_A", "/obj/FX_B"]


@pytest.mark.parametrize("text", ["做三个不同感觉的爆炸", "参考视频里的烟", "导演反馈，火花往右移"])
def test_exposed_with_permission_and_confirmation(text):
    reg = ToolRegistry()
    reg.register_core_tools(HOUDINI_TOOLS)
    schemas = reg.select_tools_for_request(text)
    engine = HarnessToolPolicyEngine(get_tool_meta=reg.get_meta)
    for name in TOOLS:
        meta = reg.get_meta(name)
        assert meta.mutating and not meta.external_mcp_visible and meta.requires_confirmation
        assert not reg.is_tool_allowed_in_mode(name, "ask")
        assert not reg.is_tool_allowed_in_mode(name, "plan_planning")
        payload = {"build_fx_study": {"effect": "explosion"}, "preview_fx_versions": {"node_paths": PATHS},
                   "revise_fx_layer": {"node_path": PATHS[0], "feedback": text, "edits": [
                       {"layer": "smoke", "offset_x": -.2, "from_frame": 3, "to_frame": 20}]}}[name]
        for mode in ("agent", "plan_executing"):
            ctx = dict(mode=mode, confirmed=False, confirm_mode=False)
            assert engine.decide(name, payload, ctx).action == "allow"
            assert engine.decide(name, payload, dict(ctx, confirm_mode=True)).action == "ask"
            assert engine.decide(name, payload, dict(ctx, confirmed=True)).action == "allow"
    for message, vision, enabled, allowed in [
            (text, True, True, True), (text, False, True, False),
            (text, True, False, False), (text+"，不要截图", True, True, False),
            (text+"，只截节点图", True, True, False)]:
        state = ToolExposureState(reg, schemas, hom_route=reg.hom_route(text), supports_vision=vision,
                                  capture_permission=capture_permission_for_request(enabled, message))
        assert {"build_fx_study", "revise_fx_layer"} <= set(state.exposed_names())
        assert ("preview_fx_versions" in state.exposed_names()) == allowed
        assert state.load("preview_fx_versions", limit=1)["success"] == allowed


def event(name, args, **data):
    return dict(tool_name=name, arguments=args, result=dict(success=True, **data))


def test_automatic_same_frame_preview_is_scoped_and_not_repeated():
    history = [event("build_fx_study", {}, verification={"created_paths": PATHS})]
    gate = VisualAcceptance(True, "多版本")
    assert gate.next_capture(history) == ("preview_fx_versions", {"node_paths": PATHS})
    assert gate.next_capture(history) is None
    assert "点代理" in gate.notice(history)
    assert VisualAcceptance(True, "多版本", []).next_capture(history) is None
    assert VisualAcceptance(False, "多版本").next_capture(history) is None
    history.append(event("preview_fx_versions", {"node_paths": PATHS}, _viewport_image="data"))
    assert gate.notice(history) == ""
    history.append(event("revise_fx_layer", {"node_path": PATHS[0]}, verification={"created_paths": ["/obj/FX_C"]}))
    assert gate.next_capture(history) == ("preview_fx_versions", {"node_paths": [PATHS[0], "/obj/FX_C"]})


@pytest.mark.parametrize("args", [
    {}, {"effect": "solver"}, {"effect": "dust", "controls": {"radius": float("inf")}},
    {"effect": "smoke", "controls": {"seed": .5}}, {"effect": "smoke", "controls": {"roll": True}},
    {"effect": "smoke", "controls": {"payload": "bad"}}, {"effect": "sparks", "versions": []},
    {"effect": "sparks", "versions": [{}]*2}, {"effect": "smoke", "versions": [{}]*4},
    {"effect": "spray", "versions": [{"style": "bad"}]},
])
def test_validation_before_creation(args):
    hou = Mock(frame=lambda: 1)
    assert not build(hou, args)["success"]
    hou.node.assert_not_called()


def test_style_overrides_and_rollback():
    hou = Mock(frame=lambda: 1001)
    args = dict(effect="explosion", controls={"radius": 3},
                versions=[{"style": "impact"}, {"style": "heavy", "controls": {"lift": .9}}])
    first, second = _designs(hou, args)
    assert first["controls"]["start"] == 1001
    assert first["controls"]["impact"] > second["controls"]["impact"]
    assert second["controls"]["radius"] == 3 and second["controls"]["lift"] == .9
    a, b = Mock(), Mock()
    hou.node.return_value.createNode.side_effect = [a, b]
    with patch("houdini_agent.utils.fx_design._build", side_effect=[{}, ValueError("wiring")]):
        result = build(hou, args)
    assert not result["success"] and not result["remaining_paths"]
    a.destroy.assert_called_once()
    b.destroy.assert_called_once()


def test_video_local_only_and_bounded(tmp_path):
    video = tmp_path / "clip name.mp4"
    video.touch()
    for binary in ("hffmpeg", "hffprobe"):
        (tmp_path / (binary+".exe")).touch()
    with patch("houdini_agent.utils.fx_reference.subprocess.run") as run:
        run.side_effect = [Mock(stdout=b"2.0"), Mock(stdout=b"x"*(WIDTH*HEIGHT*3*6))]
        duration, frames = sample(video, tmp_path)
        assert duration == 2 and len(frames) == 6
        for call in run.call_args_list:
            cmd = call.args[0]
            assert "file,pipe" in cmd and str(video) in cmd and not call.kwargs.get("shell")
            assert call.kwargs["timeout"] <= 30
        run.side_effect = [Mock(stdout=b"3600")]
        with pytest.raises(ValueError):
            sample(video, tmp_path)
        assert run.call_count == 3


def test_review_never_follows_unknown_or_animated_networks():
    hou = Mock()
    for args in ({}, {"node_paths": ["/obj/a/b"]}, {"node_paths": PATHS*2},
                 {"node_paths": [PATHS[0]]*2}):
        assert not preview(hou, args)["success"]
    hou.setUpdateMode.assert_not_called()
    with pytest.raises(ValueError):
        current_design(hou, "../bad")


def test_preview_restores_manual_after_error():
    hou = Mock()
    manual, auto = hou.updateMode.Manual, hou.updateMode.AutoUpdate
    hou.updateModeSetting.side_effect = [manual, auto]
    with patch("houdini_agent.utils.fx_preview.current_design",
               return_value=({"controls": {"start": 1, "duration": 24}}, Mock())), \
            patch("houdini_agent.utils.fx_preview._sample", side_effect=ValueError("invalid")):
        assert not preview(hou, {"node_paths": PATHS})["success"]
    assert [c.args[0] for c in hou.setUpdateMode.call_args_list] == [auto, manual]
    hou.setFrame.assert_not_called()


def test_director_notes():
    notes = parse_feedback("前半段还可以，后半段烟消散太快。右侧的烟往左偏，火焰别动，保持整体节奏")
    assert notes["time_cues"] == ["前半段", "后半段"]
    assert set(notes["compare"]) == {"direction", "decay"}
    assert notes["changes"][1]["spatial_cues"] == ["右侧", "往左"]
    valid = dict(layer="smoke", from_frame=24, to_frame=40, offset_x=-.25, region="right")
    assert _validate(valid, ("smoke",), notes)["spread"] == 1
    for patch_args in ({"layer": "flame"}, {"from_frame": 80}, {"offset_x": 0}, {"region": "unknown"},
                       {"gain": 5}, {"gain": True}, {"blend_frames": 12}):
        with pytest.raises(ValueError):
            _validate(dict(valid, **patch_args), ("smoke", "flame"), notes)
    with pytest.raises(ValueError):
        _validate(valid, ("smoke",), parse_feedback("保持烟的轮廓"))


def test_cannot_relabel_point_group():
    hou = Mock()
    node = hou.node.return_value
    node.userData.return_value = None
    node.type.return_value.category.return_value = hou.sopNodeTypeCategory()
    node.isInsideLockedHDA.return_value = node.isBypassed.return_value = False
    result = revise(hou, dict(node_path="/obj/g/p", feedback="烟往左，别动火焰", point_group="flame",
                              edits=[dict(layer="smoke", offset_x=-.2, from_frame=5, to_frame=10)]))
    assert not result["success"] and "another layer" in result["error"]
    node.geometry.assert_not_called()


def test_reference_duration_uses_shot_fps_and_never_changes_it():
    hou = Mock(frame=lambda: 1001, fps=lambda: 25)
    args = dict(effect="explosion", reference_timing={"duration_seconds": 2, "flame_seconds": .5})
    controls = _designs(hou, args)[0]["controls"]
    assert controls["duration"] == 50 and controls["flame_life"] == .25
    hou.setFps.assert_not_called()
    for change in (dict(effect="smoke"), dict(controls={"duration": 100}), dict(reference_timing={"duration_seconds": -1})):
        with pytest.raises(ValueError):
            _designs(hou, dict(args, **change))


def test_protected_time_range():
    from houdini_agent.utils.fx_revision import _check_time
    parsed = parse_feedback("前半段还可以，后半段烟消散太快")
    note = dict(layer="smoke", from_frame=1025, to_frame=1048)
    _check_time([note], parsed, {"start": 1001, "duration": 48})
    with pytest.raises(ValueError):
        _check_time([dict(note, from_frame=1024)], parsed, {"start": 1001, "duration": 48})


def test_separate_english_director_sentences_and_decimal_values():
    text = "Keep flame and sparks unchanged. Move smoke left by 0.25 during the second half."
    notes = parse_feedback(text)
    assert "smoke" not in notes["preserve"][0]["elements"]
    assert "0.25" in notes["changes"][0]["text"]
    assert notes["time_cues"] == ["second half"]
    assert "direction" in notes["compare"]
    edit = dict(layer="smoke", offset_x=-.25, from_frame=25, to_frame=48)
    _validate(edit, ("smoke",), notes)
    from houdini_agent.utils.fx_revision import _check_time
    scoped = parse_feedback("前半段烟别动，后半段烟往左")
    _validate(edit, ("smoke",), scoped, timed=True)
    _check_time([edit], scoped, {"start": 1, "duration": 48})
    with pytest.raises(ValueError):
        _check_time([dict(edit, from_frame=20)], scoped, {"start": 1, "duration": 48})
