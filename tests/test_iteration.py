import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from tests.test_import_smoke import _install_qt_stubs, _install_thirdparty_stubs

_install_thirdparty_stubs()
_install_qt_stubs()

from houdini_agent.core import iteration, run_recovery
from houdini_agent.core.harness_engine import ToolPolicyDecision
from houdini_agent.utils.undo_guard import restore_parameter


@pytest.fixture
def edit(monkeypatch):
    parm = Mock()
    parm.eval.return_value = 2.0
    parm.rawValue.side_effect = lambda: str(parm.eval())
    parm.set.side_effect = lambda v, **kwargs: setattr(parm.eval, 'return_value', v)
    parm.keyframes.return_value = ()
    parm.getReferencedParm.return_value = parm
    parm.parmTemplate.return_value = NS(
        type=lambda: 'float', minIsStrict=lambda: True, min=lambda: 0,
        maxIsStrict=lambda: True, max=lambda: 3)
    parm.isDisabled.return_value = parm.isLocked.return_value = False
    node = NS(sessionId=lambda: 12, parm=lambda n: parm)
    hou = NS(node=lambda p: node, parmTemplateType=NS(Float='float'))
    monkeypatch.setitem(sys.modules, 'hou', hou)
    label = NS(_undo_owner='a', _decided=False, update_param_diff=Mock())
    snap = dict(session_id=12, node_path='/box', param_name='size', old_raw=['1.0'],
                new_raw=['2.0'], old_value=1., new_value=2., is_tuple=False)
    entry = (label, 'modify', ['/box'], snap)

    def write(name, args, mode):
        assert mode == 'agent' and name == 'set_node_parameter'
        with pytest.raises(TypeError):
            args['node_path'] = '/other'
        after = dict(snap, old_raw=snap['new_raw'], old_value=snap['new_value'])
        parm.set(args['value'])
        after.update(new_raw=[parm.rawValue()], new_value=parm.eval())
        return dict(success=True, _undo_snapshot=after)

    tab = NS(_session_id='a', _pending_ops=[entry], _agent_mode=True, _plan_mode=False,
             _username='u', _session_agent_created_paths=set(), _refresh_node_context=Mock(),
             _tool_policy_engine=Mock(), _append_session_diagnostics_records=Mock(return_value=True),
             mcp=NS(execute_tool=Mock(side_effect=write)), _undo_operation_card=Mock(return_value=True),
             _undo_node_operation=lambda k, p, s: restore_parameter(node, s))
    tab._tool_policy_engine.decide.return_value = ToolPolicyDecision()
    return tab, iteration.Versions(entry), parm, node


def test_preview_apply_undo_preserves_first_target(edit):
    tab, track, parm, node = edit
    preview = track.preview(tab, 1)
    assert preview == (1, 5, 2.25)
    parm.set.assert_not_called()
    assert track.apply(tab, preview)
    assert track.apply(tab, track.preview(tab, 1))
    assert parm.eval() == 2.5 and track.snap['old_value'] == 1
    assert track.back(tab) and parm.eval() == 2.25
    assert track.snap['new_raw'] == ['2.25']
    assert restore_parameter(node, track.snap) and parm.eval() == 1
    assert tab._append_session_diagnostics_records.called


def test_strength_follows_negative_change(edit):
    tab, track, parm, node = edit
    track.snap.update(old_raw=['3.0'], old_value=3.)
    assert track.preview(tab, 1)[2] == 1.75
    assert track.preview(tab, -1)[2] == 2.25
    assert track.back(tab)
    tab._undo_operation_card.assert_called_once()


@pytest.mark.parametrize('reason', [
    'changed', 'locked', 'keyframe', 'different_node', 'link', 'other_tab', 'decided',
    'busy', 'ask', 'plan', 'removed', 'patched', 'denied', 'tampered', 'range', 'audit'])
def test_stale_or_unsafe_preview_cannot_write(edit, reason):
    tab, track, parm, node = edit
    preview = track.preview(tab, 1)
    if reason == 'changed':
        parm.rawValue.side_effect = lambda: '2.00'
    elif reason == 'locked':
        parm.isLocked.return_value = True
    elif reason == 'keyframe':
        parm.keyframes.return_value = [1]
    elif reason == 'different_node':
        node.sessionId = lambda: 15
    elif reason == 'link':
        parm.getReferencedParm.return_value = None
    elif reason == 'other_tab':
        tab._session_id = 'b'
    elif reason == 'decided':
        track.label._decided = True
    elif reason == 'busy':
        tab._agent_session_id = 'b'
    elif reason == 'ask':
        tab._agent_mode = False
    elif reason == 'plan':
        tab._plan_mode = True
    elif reason == 'removed':
        tab._pending_ops.clear()
    elif reason == 'patched':
        tab._tool_policy_engine.decide.return_value.patched_args = {'value': 1}
    elif reason == 'denied':
        tab._tool_policy_engine.decide.return_value.action = 'deny'
    elif reason == 'tampered':
        preview = (1, 5, 2.9)
    elif reason == 'range':
        parm.parmTemplate().max = lambda: 2.1
    elif reason == 'audit':
        tab._append_session_diagnostics_records.side_effect = OSError()
    with pytest.raises(iteration.Conflict):
        track.apply(tab, preview)
    tab.mcp.execute_tool.assert_not_called()
    assert len(track.versions) == 1


def test_vector_step_and_bounds(edit):
    tab, track, parm, node = edit
    node.parmTuple = lambda name: type('Vector', (list,), {'eval': lambda s: (2., 2.)})([parm, parm])
    track.snap.update(new_value=[2., 2.], old_value=[1., 3.], new_raw=['2.0', '2.0'], is_tuple=True)
    track.versions = [(4, dict(track.snap))]
    assert track.preview(tab, -1)[2] == [1.75, 2.25]
    for step in (0, 9):
        with pytest.raises(iteration.Conflict):
            iteration.candidate(sys.modules['hou'], track.snap, step, [2., 2.])


def test_recovery_stays_in_origin_and_never_replays_writes():
    progress = run_recovery.RunProgress(False)
    progress.started('set_node_parameter')
    progress.finished({'success': True, 'value': 'private', '_undo_snapshot': {'node_path': '/obj/a'}})
    assert '/obj/a' in progress.recent
    progress.started('create_node')
    tab = NS(_session_id='b', _agent_session_id='a', _run_progress=progress,
             _sessions={'a': {}, 'b': {}}, _conversation_history=[], _start_agent_run=Mock(),
             _add_user_message=Mock(), _fire_session_hook=Mock(), _current_provider=Mock(), client=Mock())
    run_recovery.remember(tab)
    assert not tab._sessions['b'] and 'private' not in repr(progress)
    tab._agent_session_id = None
    run_recovery.review(tab)
    tab._start_agent_run.assert_not_called()
    tab._session_id = 'a'
    run_recovery.review(tab)
    options = tab._start_agent_run.call_args[0][0]
    assert options == dict(use_agent=False, use_web=False, plan_mode=False)
    assert tab._conversation_history[-1]['role'] == 'user'
    assert progress.succeeded == 1 and progress.calls == 2


@pytest.mark.parametrize('event', ['stopped', 'failed', 'discarded'])
def test_interruption_saved_before_owner_is_released(event):
    from houdini_agent.core.runtime_state_mixin import RuntimeStateMixin
    tab = NS(_session_id='new', _agent_session_id='origin', _agent_response=Mock(),
             _sessions={'origin': {}, 'new': {}}, _run_progress=run_recovery.RunProgress(False),
             _pending_user_switch=None, _hideToolStatus=Mock(), _ensure_history_ends_with_assistant=Mock(),
             _finish_run_output=lambda: event != 'discarded')
    tab._set_running = lambda running: setattr(tab, '_agent_session_id', None)
    if event == 'stopped':
        RuntimeStateMixin._on_agent_stopped(tab)
    else:
        RuntimeStateMixin._on_agent_error(tab, 'test failure')
    assert not tab._sessions['new']
    if event == 'discarded':
        assert not tab._sessions['origin']
    else:
        assert tab._agent_session_id is None
        assert tab._sessions['origin']['recovery'] is tab._run_progress


def test_recovery_invalid_target_never_submits(monkeypatch):
    from houdini_agent.core import scene_actions
    monkeypatch.setattr(scene_actions, 'same_targets', lambda binding: False)
    tab = NS(_session_id='a', _agent_session_id=None, _show_toast=Mock(),
             _sessions={'a': {'recovery': run_recovery.RunProgress(True, {'targets': ['deleted']})}},
             _start_agent_run=Mock())
    run_recovery.review(tab)
    tab._show_toast.assert_called_once()
    tab._start_agent_run.assert_not_called()
