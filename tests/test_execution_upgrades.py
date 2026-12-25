import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock

if sys.version_info < (3, 9):
    # Shared lib/ targets the host Python, not the standalone 3.8 test runner.
    from tests.test_import_smoke import _install_thirdparty_stubs
    _install_thirdparty_stubs()

from houdini_agent.core.agent_execution import execute_agent_request
from houdini_agent.utils.ai_client import AIClient


def test_retry_delivers_only_successful_attempt():
    client = Mock()
    client.is_stop_requested.return_value = False
    client.chat_stream.return_value = iter([
        dict(type='thinking', content='discard'), dict(type='content', content='ABC'),
        dict(type='attempt_reset'), dict(type='content', content='ABC DEF'),
        dict(type='done', usage={'total_tokens': 5})])
    events = Mock()
    result = execute_agent_request(client, NS(tools=[], messages=[]), mode='ask', model='m',
        provider='of3d', enable_thinking=True, supports_vision=False, context_limit=4096,
        events=events, tool_exposure=None, run_limits={}, plan_resume=None,
        initial_actual_tokens=0, state_context='')
    assert result['content'] == 'ABC DEF'
    events.content.assert_called_once_with('ABC DEF')
    events.thinking.assert_not_called()


def test_failure_corrections_are_scoped():
    client = object.__new__(AIClient)
    for fields, expected in [({'partial': True}, 'entire batch'),
                             ({'thread_still_running': True}, 'get_operation_status'),
                             ({'error_code': 'parameter_locked'}, 'get_parameter_schema')]:
        answer = client._compress_tool_result('set_node_parameter', dict(success=False, error='bad', **fields))
        assert expected in answer


def test_checkpoint_retains_only_review_facts(tmp_path):
    from houdini_agent.core.run_recovery import RunProgress
    from houdini_agent.core.session_state import SessionState
    from houdini_agent.core.workspace_persistence import save_workspace, load_restore_plan

    progress = RunProgress(False, selection={'host': 'private', 'targets': [['/obj/a', 'box', 11]]})
    progress.started('create_node')
    progress.finished({'partial': True, 'verification': {'created_paths': ['/obj/b']},
                       'data': {'failed': [{'path': '/obj/c'}]}, 'code': 'private'})
    state = SessionState('a', 'now', [{'role': 'user', 'content': 'check'}],
                         interruption=progress.checkpoint())
    assert save_workspace(tmp_path, {'a': state}, [('a', 'A')], 'a')
    raw = load_restore_plan(tmp_path).sessions[0][2].interruption
    assert 'private' not in repr(raw)
    restored = RunProgress.from_checkpoint(raw)
    assert restored.restored and not restored.read_only and restored.selection is None
    assert restored.failed_paths == ['/obj/c'] and restored.applied_paths == ['/obj/b']
    assert restored.recent == ['/obj/a']
    assert RunProgress.from_checkpoint(dict(raw, failed=['/obj/../secret'])) is None
    assert RunProgress.from_checkpoint(dict(raw, calls='0')) is None


def test_compaction_context_uses_latest_host_state():
    from houdini_agent.core.task_evidence import TaskEvidence
    evidence = TaskEvidence([dict(node_path='/obj/a', frame=1, metric='point_count', expected=8)])
    before = evidence.compaction_state()
    evidence.observe('create_node', {}, {'success':True, 'verification':{
        'status':'verified', 'node_path':'/obj/a', 'code':'never_store'}},
        frame=1, version='21', scene='private.hip', hou=None)
    after = evidence.compaction_state()
    assert before != after and '/obj/a' in after and 'private' not in after and 'never_store' not in after


def test_skill_discovery_paraphrases_and_custom_terms():
    from houdini_agent.skills import list_skills, get_skill_diagnostics
    from houdini_agent.skills._intent import intent_weights
    from scripts.evaluate_skill_routing import PARAPHRASES
    for query, expected in PARAPHRASES:
        found = [item['name'] for item in list_skills(query=query, limit=3)]
        assert (expected in found if expected else not found), (query, found)
    assert not any('_intent.py' in str(item) for item in get_skill_diagnostics())
    assert intent_weights('validate showpalette', ['palette'], {'palette': 'check ShowPalette'}) == {'palette': 2}


def test_ask_retry_can_rewind_live_preview():
    from houdini_agent.core.agent_execution import ExecutionEvents
    client = Mock()
    client.is_stop_requested.return_value = False
    text = []
    boundaries = []

    def stream(**kwargs):
        yield {'type':'content', 'content':'first'}
        assert text == ['first']
        yield {'type':'attempt_reset'}
        yield {'type':'content', 'content':'replacement'}
        yield {'type':'done'}

    def boundary(reset):
        boundaries.append(reset)
        if reset:
            text.clear()

    client.chat_stream = stream
    events = ExecutionEvents(Mock(), text.append, Mock(), Mock(), Mock(), Mock(), Mock(), Mock(), boundary)
    result = execute_agent_request(client, NS(tools=[], messages=[]), mode='ask', model='m',
        provider='of3d', enable_thinking=True, supports_vision=False, context_limit=4096,
        events=events, tool_exposure=None, run_limits={}, plan_resume=None,
        initial_actual_tokens=0, state_context='')
    assert boundaries == [False, True] and text == [result['content']] == ['replacement']
