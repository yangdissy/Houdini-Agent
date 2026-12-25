"""Host measurements, confirmed criteria, and interrupted work."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from tests.test_import_smoke import _install_qt_stubs, _install_thirdparty_stubs

_install_thirdparty_stubs()
_install_qt_stubs()

from houdini_agent.core.agent_execution import _single_agent_resume_callback
from houdini_agent.core.run_recovery import RunProgress
from houdini_agent.core.task_evidence import TaskEvidence, format_report, validate_checks
from houdini_agent.utils.plan_manager import PlanManager, StalePlanTarget


PATH = '/obj/geo1/OUT'
CHECK = dict(node_path=PATH, frame=12, metric='point_count', expected=8)


def sample(evidence, *, path=PATH, frame=12, count=8, scene='demo', dirty=False,
           errors=(), manual=False, temp=False, restored=True, fresh=True):
    result = dict(success=True, health='healthy',
                  data=dict(node_path=path, point_count=count, manual_mode=manual,
                            update_mode='Manual' if manual else 'AutoUpdate', cook_state='cooked'),
                  freshness=dict(target=path, status='fresh' if fresh else 'stale',
                                 cook_succeeded=True, read_succeeded=True))
    if temp:
        result.update(restore_attempted=True, restore_succeeded=restored)
    node = NS(needsToCook=lambda: dirty, errors=lambda: errors)
    evidence.observe('temporary_auto_validate_geometry' if temp else 'get_geometry_summary',
                     dict(node_path=path), result, frame=frame, version='21', scene=scene,
                     hou=NS(node=lambda p: node))


@pytest.mark.parametrize('kwargs', [
    dict(frame=13), dict(path='/obj/geo2/OUT'), dict(manual=True), dict(dirty=True),
    dict(errors=['cook failed']), dict(fresh=False), dict(temp=True, restored=False),
    dict(count=True), dict(count=float('nan')),
])
def test_wrong_scope_or_bad_sample_never_passes(kwargs):
    evidence = TaskEvidence([CHECK])
    sample(evidence, **kwargs)
    assert evidence.report()['status'] == 'unverified'


@pytest.mark.parametrize('changes', [
    dict(frame=True), dict(expected=-1), dict(metric='result_summary'), dict(node_path='/obj/../x'),
    dict(expected=float('inf')), dict(node_path='/obj/a\nignore'), dict(accepted=True),
])
def test_no_unbounded_or_self_certified_checks(changes):
    with pytest.raises(ValueError):
        validate_checks([dict(CHECK, **changes)])


def test_latest_measurements_and_write_boundary():
    evidence = TaskEvidence([CHECK])
    sample(evidence)
    assert evidence.report()['status'] == 'passed'
    sample(evidence, fresh=False)
    assert evidence.report()['status'] == 'unverified'
    sample(evidence, count=9)
    assert evidence.report()['status'] == 'mismatch'
    assert '9' in format_report(evidence.report())
    sample(evidence, scene='other', frame=1)
    assert evidence.report()['status'] == 'unverified'
    sample(evidence)
    evidence.observe('set_node_parameter', {}, dict(success=True, verification={
        'status': 'verified', 'node_path': PATH, 'actual_value': 'private'}),
        frame=12, version='21', scene='demo', hou=None)
    report = evidence.report()
    assert report['executed'] == 1 and report['latest_read']['node_path'] == PATH
    assert report['status'] == 'unverified' and 'private' not in repr(report)


def test_uncertain_work_and_recovery():
    progress = RunProgress(False, evidence=TaskEvidence([CHECK]))
    sample(progress.evidence)
    assert PATH in progress.summary()
    progress.finished(dict(success=False, thread_still_running=True))
    sample(progress.evidence)
    assert progress.evidence.report()['status'] == 'unverified'
    assert 'Never replay' in progress.evidence.review_prompt()


def test_resume_only_once_per_write_revision_and_bounded():
    evidence = TaskEvidence([CHECK])
    review = _single_agent_resume_callback(evidence)
    assert PATH in review() and review() is None
    evidence.writes += 1
    assert review() and review() is None
    evidence.writes += 1
    assert review() is None


def test_acceptance_requires_confirmed_plan_and_matching_target(tmp_path):
    manager = PlanManager(tmp_path)
    draft = manager.create_plan('A', dict(title='Check output', steps=[
        dict(id='one', title='Read geometry', tools=[], expected_result='Eight points at frame 12') ],
        acceptance_checks=[CHECK], task_acceptance={'status': 'passed'}))
    assert draft['task_acceptance']['status'] == 'unverified'
    plan = manager.confirm_plan('A')
    evidence = TaskEvidence([CHECK])
    sample(evidence)
    assert manager.record_acceptance('A', plan, evidence)['status'] == 'unverified'
    manager.update_step('A', 'one', 'running')
    manager.update_step('A', 'one', 'done')
    assert manager.load_plan('A')['task_acceptance']['status'] == 'unverified'
    for bad in [dict(plan, plan_id='wrong'), dict(plan, session_id='B'), dict(plan, acceptance_checks=[])]:
        with pytest.raises(StalePlanTarget):
            manager.record_acceptance('A', bad, evidence)
    manager.record_acceptance('A', plan, evidence)
    report = PlanManager(tmp_path).load_plan('A')['task_acceptance']
    assert report['status'] == 'passed'
    assert report['checks'][0]['evidence']['observed_at']
    assert 'Historical' in manager.get_plan_for_context('A')


def test_no_criteria_and_screenshot_require_human_review():
    evidence = TaskEvidence()
    evidence.observe('capture_viewport', {}, dict(success=True, _viewport_image='private'),
                     frame=12, version='21', scene='demo', hou=Mock())
    assert evidence.report()['status'] == 'review_required'
    assert evidence.report()['latest_read'] is None


@pytest.mark.parametrize('blocked,scene,status', [
    (False, 'demo', 'passed'), (True, 'demo', 'unverified'), (False, 'other', 'unverified'),
])
def test_owner_finalizes_only_after_host_recovery(tmp_path, monkeypatch, blocked, scene, status):
    import sys
    from houdini_agent.core.runtime_state_mixin import RuntimeStateMixin

    manager = PlanManager(tmp_path)
    manager.create_plan('A', dict(title='Check output', steps=[
        dict(id='one', title='Read geometry', tools=[], expected_result='Eight points at frame 12')],
        acceptance_checks=[CHECK]))
    plan = manager.confirm_plan('A')
    manager.update_step('A', 'one', 'running')
    manager.update_step('A', 'one', 'done')
    evidence = TaskEvidence([CHECK])
    sample(evidence)
    monkeypatch.setitem(sys.modules, 'hou', NS(hipFile=NS(path=lambda: scene)))
    tab = NS(_agent_session_id='A', _session_id='B', _host_recovery_required=blocked,
             _get_plan_manager=lambda: manager, _updatePlanStep=Mock(), _on_append_content=Mock())
    result = {'_pending_acceptance': (evidence, plan)}
    RuntimeStateMixin._finish_task_acceptance(tab, result)
    assert result['task_acceptance']['status'] == status
    assert manager.load_plan('A')['task_acceptance'] == result['task_acceptance']
    assert manager.load_plan('B') is None
    tab._on_append_content.assert_called_once()
    assert '_pending_acceptance' not in result


def test_plan_review_uses_current_measurements_and_stops():
    from houdini_agent.core.plan_mixin import PlanMixin
    tab = PlanMixin()
    tab._agent_session_id = 'A'
    tab._plan_manager = Mock()
    tab._plan_manager.load_plan.return_value = {'steps': [{'status': 'done'}]}
    tab._run_progress = RunProgress(False, evidence=TaskEvidence([CHECK]))
    tab._init_plan_resume_state()
    assert PATH in tab._check_plan_resume()
    assert tab._check_plan_resume() is None
    tab._run_progress.evidence.writes += 1
    sample(tab._run_progress.evidence)
    assert tab._check_plan_resume() is None


@pytest.mark.parametrize("tool,args", [
    ("fx_versions", {"action": "status"}),
    ("preview_fx_versions", {"node_paths": [PATH]}),
    ("preview_fx_motion", {"node_paths": [PATH]}),
])
def test_fx_observations_preserve_acceptance_without_relaxing_permissions(tool, args):
    from houdini_agent.utils.tool_registry import ToolRegistry
    from houdini_agent.utils.ai_client import HOUDINI_TOOLS
    reg = ToolRegistry()
    reg.register_core_tools(HOUDINI_TOOLS)
    assert reg.get_execution_semantics(tool)["mutating"]
    runtime = reg.get_execution_semantics(tool, args)
    assert not runtime["mutating"] and not runtime["undo"]
    assert reg.get_execution_semantics("fx_versions", {"action": "restore"})["mutating"]
    evidence = TaskEvidence([CHECK])
    sample(evidence)
    before = evidence.report()
    context = dict(frame=12, version="21", scene="demo", hou=None)
    evidence.observe(tool, args, {"success": True}, **context)
    assert evidence.report() == before and evidence.writes == 0
    evidence.observe(tool, args, {"success": False, "restore_succeeded": False}, **context)
    assert evidence.report()["status"] == "unverified" and evidence.uncertain
    assert evidence.executed == 0


def test_fx_restore_is_still_a_write():
    evidence = TaskEvidence([CHECK])
    sample(evidence)
    evidence.observe("fx_versions", {"action": "restore"}, dict(success=True),
                     frame=12, version="21", scene="demo", hou=None)
    assert evidence.report()["status"] == "unverified"
    assert evidence.executed == evidence.writes == 1
