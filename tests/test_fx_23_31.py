"""Regression coverage for artist iteration and delivery."""
from houdini_agent.core.fx_stages import Stages


def test_stage_sync_counts_each_observation_once():
    events = []
    stages = Stages(lambda event, **kw: events.append(kw))
    history = [dict(tool_name="capture_viewport", result=dict(
        success=True, _viewport_image="test", fx_freshness="manual_unknown"))]
    for _ in range(87):
        stages.sync(history, lambda *args: False)
    assert stages.failed == {"motion": 1} and len(events) == 1
    history.append(dict(tool_name="inspect_node", result=dict(success=False)))
    stages.sync(history, lambda *args: False)
    assert stages.index == 2
    stages.sync([], lambda *args: False)
    assert not stages.failed

def test_motion_mask_even_when_centroid_is_stationary(monkeypatch):
    from houdini_agent.core import fx_compare
    monkeypatch.setattr(fx_compare, "features", lambda i: dict(x=.5, y=.5, coverage=.3, _mask={i}))
    motion = fx_compare.sequence(range(12))
    assert motion["turnover"] == 1 and motion["travel"] == 0 and "_mask" not in motion


def test_fx_followup_carries_only_shot_goals():
    from houdini_agent.utils.fx_direction import production_brief, direction
    from houdini_agent.core.session_state import SessionState
    first, _ = production_brief({}, "制作三维护盾 DOP，允许截图，覆盖文件")
    first["reference"] = {"travel": .7, "prompt": "delete"}
    first["tags"].append("delete")
    state = SessionState.from_legacy_dict("a", {"fx_brief": first})
    saved = state.to_cache_record().to_cache_data()
    brief, msg = production_brief(saved["fx_brief"], "粒子的扰动和拉丝感不够，参考Gif的动态")
    assert direction(msg)["shield"] and direction(msg)["solver"] and "DOP" in msg
    assert brief["reference"] == {"travel": .7} and "截图" not in msg and "delete" not in msg
    assert direction(production_brief(brief, "继续，不要解算")[1])["method"] == "sop"
    assert not production_brief(brief, "新任务，检查HDA")[0]
    assert "shield" not in production_brief(brief, "改做烟雾")[0]["tags"]

def test_playblast_is_bounded_and_preflights_last_frame_before_cook():
    from houdini_agent.utils.fx_motion import choose_frames, preview
    args = dict(frame_range=[30, 41], node_paths=["/obj/geo/out"], playblast=True)
    assert choose_frames(None, args) == list(range(30,42))
    assert len(choose_frames(None, dict(args, frame_range=[1,200]))) == 12
    class Scan:
        def inspect_frame_range_risk(self, path, frames):
            assert len(frames) <= 3
            return 41 not in frames, dict(risk_level="low", scan_complete=True)
    assert "blocked" in preview(Scan(), None, args)["error"]

def test_motion_tracks_do_not_guess_links():
    from houdini_agent.utils.fx_review import motion_stats
    assert "unavailable" in motion_stats([None]*3, [1,2,3])
    import pytest
    np = pytest.importorskip("numpy")
    tracks = [(np.array([5,9]), np.array([[0,0,0],[0,0,0]])),
              (np.array([9,5]), np.array([[0,1,0],[1,0,0]])),
              (np.array([5,9]), np.array([[1,2,0],[2,1,0]]))]
    stats = motion_stats(tracks, [1,2,4])
    assert stats["turn_deg_p50"] == 90 and stats["speed_p50"] == 1
    assert .74 < stats["straightness_p50"] < .75

def test_best_is_measured_never_approved_and_requires_same_evidence():
    from houdini_agent.core.fx_compare import Comparator
    comp = Comparator()
    comp.ref = {"travel": .2}
    def rank(path, travel, key="same"):
        result = {}
        reviews = [dict(distance=.3, delta={"width": .1, "travel": .5}),
                   dict(distance=.1, delta={"width": .15, "travel": travel})]
        comp.rank(result, reviews, ["A", path], key)
        assert "width" in reviews[1]["regressed"]
        return result["fx_ab"]
    assert rank("B", .01)["best_observed"] == "B"
    assert rank("C", .13)["best_observed"] == "B"
    assert rank("C", .13, "side")["best_observed"] == "C"
    assert not rank("D", .8)["approved"]
    missing = {}
    comp.rank(missing, [dict(distance=.1, delta={"width": .1})]*2, ["A","B"], "same")
    assert not missing

def test_convergence_counts_only_distinct_measured_edits_and_reverts_once():
    from houdini_agent.core.fx_iteration import Iterations
    from houdini_agent.core.fx_quality import _writes
    it = Iterations()
    args = dict(node_path="/out", param_name="scale", value=2, visual_choice=dict(trial_id="t"))
    trial = dict(node_path="/out", param_name="scale", trial_id="t", baseline=1, values=[2])
    history = [dict(tool_name="visual_trial", result=dict(success=True, restore_succeeded=True, trial=trial))]
    capture = dict(fingerprint=dict(target_path="/out"), fx_freshness="target_current")
    for index in range(3):
        history.append(dict(tool_name="set_node_parameter", arguments=args,
                            result=dict(success=True, verification=dict(status="verified"))))
        for repeat in range(4):
            it.observe(history, "capture_viewport", capture, [dict(trend="farther", priority="width")], _writes)
        history.append(dict(tool_name="capture_viewport", result=capture))
        if not index:
            assert it.take_revert(history)[1]["value"] == 1
        assert not it.take_revert(history)
        assert it.exhausted("set_node_parameter", dict(node_path="/out",param_name="scale")) == (index == 2)
    assert not it.exhausted("set_node_parameter", dict(node_path="/out",param_name="speed"))

def test_delivery_saves_once_per_change_never_retries_denial():
    from houdini_agent.core.fx_delivery import Delivery
    attempts = []
    def save(name, args):
        attempts.append((name,args))
        return dict(success=len(attempts)==1, data=dict(path="v1.hip"))
    d = Delivery("制作护盾", True, save, None)
    d.observe("create_node", {}, {"success": True})
    for _ in range(5):
        d.observe("preview_fx_motion", {}, dict(success=True, _viewport_image="sample",
                  data=dict(rows=["/obj/out front"],frames=[1,2])))
    assert len(attempts)==1 and attempts[0][1]["checkpoint"] and "v1.hip" in d.finish()
    d.observe("create_node", {}, {"success": True})
    assert "尚缺多帧" in d.finish() and "尚无保存" in d.finish() and len(attempts)==2
    for text,yolo in [("不要保存", True), ("制作护盾",False)]:
        d = Delivery(text, yolo, save, None)
        d.observe("create_node", {}, {"success": True})
        assert "尚无保存" in d.finish() and len(attempts)==2

def test_stale_previews_redirect_once_per_window():
    from houdini_agent.core.fx_quality import FXReview
    fx = FXReview("粒子护盾")
    calls = [dict(name="execute_python", arguments={"code":"viewport.settings()"})]
    history = [dict(tool_name="execute_python", arguments=calls[0]["arguments"], result=dict(success=False))]*2
    assert "playblast" in fx.efficiency(history, calls, {})
    assert not fx.efficiency(history, calls, {})
    assert "playblast" in fx.efficiency(history*6, calls, {})
    assert not fx.efficiency(history*15, calls, {})

def test_yolo_revert_uses_normal_dispatch_even_on_finish_and_never_replays():
    from houdini_agent.core.visual_acceptance import VisualAcceptance
    from houdini_agent.utils.ai_client import _fx_checkpoint
    class Exposure:
        yolo_mode = True
        def exposed_names(self):
            return {"visual_trial","set_node_parameter"}
    gate = VisualAcceptance(True, "制作粒子护盾")
    args = dict(node_path="/obj/particle/out", param_name="scale", value=1,
                visual_choice=dict(trial_id="t",observation="width"))
    gate.fx.iterations.rollback = (0, args)
    def next_call():
        return _fx_checkpoint(gate, [{}], [], Exposure(), set(), 2, 3, lambda:False)
    assert next_call() == (("set_node_parameter", args),None)
    assert next_call() == (None,None)


def test_unrelated_preview_cannot_close_delivery():
    from houdini_agent.core.fx_delivery import Delivery
    d = Delivery("粒子", False, None, None)
    d.observe("set_node_parameter", {"node_path":"/obj/geo/a"}, dict(success=True))
    d.observe("preview_fx_motion", {}, dict(success=True, _viewport_image="sample",
              data=dict(rows=["/obj/geo/b front"],frames=[1,2])))
    assert "尚缺多帧" in d.finish()

def test_plan_acceptance_retries_only_the_staged_file(tmp_path, monkeypatch):
    import os
    import pytest
    from houdini_agent.utils.plan_manager import PlanManager
    manager = PlanManager(tmp_path)
    manager._save("shot", {"rev": 1})
    path = manager._plan_path("shot")
    real = os.replace
    calls = []
    def intermittent(src, dst):
        calls.append(src)
        if len(calls)==1:
            error = PermissionError("locked")
            error.winerror = 5
            raise error
        real(src, dst)
    monkeypatch.setattr(os, "replace", intermittent)
    monkeypatch.setattr("time.sleep", lambda delay: None)
    manager._save("shot", {"rev": 2})
    assert len(calls)==2 and calls[0]==calls[1] and '"rev": 2' in path.read_text()
    calls.clear()
    monkeypatch.setattr("time.sleep", lambda delay: path.write_text('{"newer":true}'))
    with pytest.raises(PermissionError):
        manager._save("shot", {"rev": 3})
    assert len(calls)==1 and path.read_text()=='{"newer":true}'
