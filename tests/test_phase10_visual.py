from unittest.mock import Mock, patch

import pytest
from tests.test_import_smoke import _install_thirdparty_stubs
_install_thirdparty_stubs()

from houdini_agent.core.visual_acceptance import VisualAcceptance, VisualTrials, capture_permission_for_request
from houdini_agent.core.agent_request_assembly import ToolExposureState
from houdini_agent.core.tool_result_store import ToolResultStore
from houdini_agent.utils.ai_client import HOUDINI_TOOLS
from houdini_agent.utils.tool_registry import ToolRegistry
from houdini_agent.utils import visual_trial as trial


def event(name, args=None, **result):
    return dict(tool_name=name, arguments=args or {}, result=dict(success=True, **result))


def test_hom_view_changes_require_a_new_image_after_each_write():
    gate = VisualAcceptance(True, "adjust geometry")
    write = event("execute_python", {"code": "node.parm('tx').set(2)"})
    image = event("capture_viewport", _viewport_image="after", fingerprint={"frame": 3})
    assert gate.next_capture([write]) == ("capture_viewport", {})
    assert gate.next_capture([write, image]) is None
    assert gate.next_capture([write, image, write]) == ("capture_viewport", {})
    assert gate.next_capture([write, image, event("execute_python", {"page": 2})]) is None
    assert VisualAcceptance(True, "check files").next_capture([write]) is None
    query = event("execute_python", {"code": "result = hou.node('/obj/g').path()"})
    assert VisualAcceptance(True, "geometry").next_capture([query]) is None
    assert VisualAcceptance(True, "geometry", set()).next_capture([write]) is None
    assert VisualAcceptance(False, "geometry").notice([write])
    assert VisualAcceptance(True, "layout").next_capture([event("execute_python", {
        "hom_checks": [{"node_path": "/obj/g/out", "new_node": True}]})]) == (
            "capture_network", {"network_path": "/obj/g"})


def test_comparison_requires_matching_pose_frame_and_projection():
    fp = dict(frame=10, viewport="persp1", resolution=[640,360], camera_path="", camera_mode="free",
              view_signature="abc")
    for change in ({}, {"frame": 11}, {"view_signature": "changed"}, {"view_signature": None},
                   {"resolution": [1920,1080]}, {"camera_path": "/obj/a"}):
        gate = VisualAcceptance(True, "geometry")
        before = event("capture_viewport", _viewport_image="base", fingerprint=fp)
        gate.annotate("capture_viewport", before["result"], [])
        after = event("capture_viewport", _viewport_image="end", fingerprint=dict(fp, **change))
        gate.annotate("capture_viewport", after["result"], [before, event("execute_python")])
        assert after["result"]["comparison"] == ("inconclusive" if change else "matching_view")


def test_visual_trial_registry_permission_and_limits():
    reg = ToolRegistry()
    reg.register_core_tools(HOUDINI_TOOLS)
    name = "visual_trial"
    meta = reg.get_meta(name)
    assert meta.mutating and meta.requires_confirmation and not meta.external_mcp_visible
    assert not meta.concurrency_safe
    schemas = reg.select_tools_for_request("视觉调参")
    for vision, mode, message, enabled, expected in [
        (True, "agent", "视觉调参", True, True), (True, "ask", "请截图", True, False),
        (True, "plan_planning", "请截图", True, False), (True, "agent", "只看节点图", True, False),
        (True, "agent", "不要截图", True, False), (False, "agent", "视觉调参", True, False),
        (True, "agent", "视觉调参", False, False)]:
        exposure = ToolExposureState(reg, schemas, mode=mode, supports_vision=vision,
            capture_permission=capture_permission_for_request(enabled, message, mode))
        assert (name in exposure.exposed_names()) == expected
        assert exposure.load(name, limit=1)["success"] == expected


ARGS = dict(node_path="/obj/g/xform", frames=[1, 2], param_name="tx", values=[2, 3], goal="shape")


@pytest.mark.parametrize("bad", [dict(frames=[]), dict(frames=[2,1]), dict(frames=[1,1]),
    dict(frames=[1,2,3,4]), dict(frames=[True]), dict(values=[1,2,3]), dict(values=[True]),
    dict(values=[float("nan")]), dict(values=[3,3]), dict(goal=" "), dict(output_path="viewport.jpg")])
def test_invalid_requests_do_not_touch_houdini(bad):
    hou, client = Mock(), Mock()
    assert trial.run(client, hou, dict(ARGS, **bad))["execution_stage"] == "not_started"
    hou.setFrame.assert_not_called()
    client._capture_viewport.assert_not_called()


def test_unsafe_or_unreadable_output_never_changes_frames():
    hou, client = Mock(), Mock()
    for risk in [dict(risk_level="high", scan_complete=True), dict(risk_level="low", scan_complete=False)]:
        client.inspect_frame_range_risk.return_value = True, risk
        assert not trial.run(client, hou, ARGS)["success"]
    hou.setFrame.assert_not_called()
    hou.node.assert_not_called()


def test_only_last_trial_candidate_can_be_accepted_once():
    state = VisualTrials()
    data = dict(ARGS, trial_id="a", baseline=1)
    preview = Mock(return_value=dict(success=True, restore_succeeded=True, trial=data, _viewport_image="sheet"))
    def compare():
        return state.dispatch("visual_trial", ARGS, preview, allowed=True, mutating=True)
    accepted = Mock(return_value={"success": True})
    def keep(identifier="a", value=2):
        return state.dispatch("set_node_parameter", dict(node_path=ARGS["node_path"], param_name="tx", value=value,
            visual_choice=dict(trial_id=identifier, observation="row 2, frame 2")), accepted, allowed=True, mutating=True)
    assert compare()["success"]
    assert not keep("bad")["success"] and not keep(value=9)["success"]
    assert keep()["success"]
    assert accepted.call_args.args[0]["_visual_baseline"] == data
    assert not keep()["success"]
    assert compare()["success"] and not compare()["success"]
    assert preview.call_count == 2
    state.dispatch("execute_python", {}, lambda args: {}, allowed=True, mutating=True)
    assert not keep()["success"]


def test_restore_failure_freezes_further_writes():
    state = VisualTrials()
    fail = lambda args: dict(success=False, restore_succeeded=False)
    state.dispatch("visual_trial", {}, fail, allowed=True, mutating=True)
    write = Mock()
    assert not state.dispatch("execute_python", {}, write, allowed=True, mutating=True)["success"]
    write.assert_not_called()


def test_stop_discards_partial_pixels_and_restores_everything():
    from contextlib import nullcontext
    hou, node, parm, client = Mock(), Mock(), Mock(), Mock()
    hou.frame.return_value = 17.5
    hou.undos.disabler.return_value = nullcontext()
    parm.rawValue.return_value = "0"
    parm.keyframes.return_value = []
    parm.getReferencedParm.return_value = parm
    parm.isLocked.return_value = False
    with patch.object(trial, "_prepare", return_value=(node, parm, 0.0)), patch.object(
            trial, "_sample", side_effect=[({}, b"a"), ({}, b"b"), RuntimeError("cancelled")]):
        parm.rawValue.side_effect = ["2", "0"]
        result = trial.run(client, hou, ARGS)
        assert result["restore_succeeded"] and not result["success"] and "_viewport_image" not in result
        assert parm.set.call_args.args[0] == 0
        assert hou.setFrame.call_args.args[0] == 17.5


def test_large_sheets_remain_attachments(tmp_path):
    store = ToolResultStore(tmp_path, "visual", threshold=10)
    result = store.archive_if_large("visual_trial", dict(success=True, result="preview", _viewport_image="abc"*500))
    assert result["_viewport_image"] and result["stored"]
    with pytest.raises(KeyError):
        store.read(result["result_ref"], pointer="/_viewport_image")

def test_one_guarded_revert_only_if_the_candidate_still_matches():
    state = VisualTrials()
    state.pending = dict(ARGS, trial_id="a", baseline=1, identity=["test.hip", 7])
    choice = dict(node_path=ARGS["node_path"], param_name="tx", value=2,
                  visual_choice=dict(trial_id="a", observation="row 2"))
    def select(args):
        return state.dispatch("set_node_parameter", args,
            lambda a: dict(success=True, verification=dict(actual_value=args["value"])),
            allowed=True, mutating=True)
    assert select(choice)["success"]
    assert state.pending["rollback"] and state.pending["values"] == [1]
    hou, node, parm = Mock(), Mock(), Mock()
    hou.hipFile.path.return_value = "test.hip"
    node.sessionId.return_value = 7
    with patch.object(trial, "_target", return_value=(node, parm)):
        parm.rawValue.return_value = "4"
        with pytest.raises(ValueError):
            trial.check_current(None, hou, state.pending)
        parm.rawValue.return_value = "2"
        trial.check_current(None, hou, state.pending)
        node.sessionId.return_value = 8
        with pytest.raises(ValueError):
            trial.check_current(None, hou, state.pending)
    assert not select(choice)["success"]
    assert select(dict(choice, value=1))["success"]
    assert not select(dict(choice, value=1))["success"]

def test_visual_trial_respects_step_confirmation():
    from houdini_agent.core.harness_engine import HarnessToolPolicyEngine
    reg = ToolRegistry()
    reg.register_core_tools(HOUDINI_TOOLS)
    engine = HarnessToolPolicyEngine(get_tool_meta=reg.get_meta)
    for mode in ("agent", "plan_executing"):
        ctx = dict(mode=mode, confirmed=False, confirm_mode=False)
        assert engine.decide("visual_trial", ARGS, ctx).action == "allow"
        assert engine.decide("visual_trial", ARGS, dict(ctx, confirm_mode=True)).action == "ask"
        assert engine.decide("visual_trial", ARGS, dict(ctx, confirmed=True)).action == "allow"


def test_changed_view_during_trial_discards_the_entire_sheet():
    node, hou, client = Mock(), Mock(), Mock()
    client._stop_event = None
    node.errors.return_value = ()
    node.needsToCook.return_value = False
    node.path.return_value = ARGS["node_path"]
    hou.frame.return_value = 1
    fp = dict(frame=1, viewport="persp1", target_path=node.path(), view_signature="before")
    client._capture_viewport.return_value = dict(success=True, fingerprint=dict(fp, view_signature="after"))
    with pytest.raises(RuntimeError, match="Comparison rejected"):
        trial._sample(client, hou, node, 1, fp)
