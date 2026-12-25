"""Regression tests for writes that change less or more than requested."""
import sys
from unittest.mock import Mock, patch

import pytest

from tests.test_import_smoke import _install_qt_stubs
_install_qt_stubs()

from houdini_agent.core.run_recovery import RunProgress
from houdini_agent.core.streaming_tool_executor import StreamingToolExecutor
from houdini_agent.utils.mcp import client
from houdini_agent.utils.undo_guard import restore_parameter


@pytest.fixture
def scene(monkeypatch):
    nodes = {}
    for i, path in enumerate(('/a', '/b', '/c')):
        node = nodes[path] = Mock()
        node.path.return_value = path
        node.sessionId.return_value = i
        node.children.return_value = node.parms.return_value = ()
        node.inputConnections.return_value = node.outputConnections.return_value = ()
        node.position.return_value = (0, 0)
        node.isBypassed.return_value = node.isDisplayFlagSet.return_value = node.isRenderFlagSet.return_value = False
        node.comment.return_value = ''
        node.type.return_value.name.return_value = 'null'
        node.isTemplateFlagSet.return_value = False
        parm = node.parm.return_value
        parm.value = 1
        parm.path.return_value = path + '/size'
        parm.getReferencedParm.return_value = parm
        parm.expression.side_effect = RuntimeError('constant')
        parm.keyframes.return_value = ()
        parm.eval.side_effect = lambda p=parm: p.value
        parm.rawValue.side_effect = lambda p=parm: str(p.value)
        parm.set.side_effect = lambda value, p=parm, **kwargs: setattr(p, 'value', value)
    host = Mock()
    host.node.side_effect = nodes.get
    monkeypatch.setitem(sys.modules, 'hou', host)
    monkeypatch.setattr(client, 'hou', host)
    return object.__new__(client.HoudiniMCP), nodes


def test_single_tuple_and_batch_references(scene):
    mcp, nodes = scene
    a, b, c = [n.parm('size') for n in nodes.values()]
    b.getReferencedParm.return_value = a
    result = mcp._tool_set_node_parameter(dict(node_path='/b', param_name='size', value=2))
    assert not result['success'] and '/a/size' in result['error']
    vec = Mock()
    vec.__iter__ = lambda self: iter((c, b))
    vec.__len__ = lambda self: 2
    vec.eval.return_value = (1, 1)
    nodes['/c'].parm.return_value = None
    nodes['/c'].parmTuple.return_value = vec
    assert not mcp.set_parameter('/c', 'vec', [2, 2])[0]
    vec.set.assert_not_called()
    nodes['/c'].parm.return_value = c
    result = mcp._tool_batch_set_parameters(dict(node_paths=['/b', '/c'], param_name='size', value=3))
    assert result['success'] and result['partial'] and not result['replay_safe']
    assert [entry['path'] for entry in result['data']['set']] == ['/c']
    assert c.value == 3
    a.set.assert_not_called()
    b.set.assert_not_called()
    snap, = result['_undo_snapshot']['parameters']
    assert restore_parameter(nodes['/c'], snap) and c.value == 1
    progress = RunProgress(False)
    progress.started('batch_set_parameters')
    progress.finished(result)
    assert not progress.succeeded and progress.partial == 1
    assert '/c' in progress.summary() and '/b' in progress.summary()


@pytest.mark.parametrize('same_round', [True, False])
def test_partial_create_invalidates_cached_network(same_round):
    state = []
    def dispatch(tool, args):
        if tool == 'create_nodes_batch':
            state.append('box')
            return dict(success=False, error='bad parameter', partial=True, replay_safe=False)
        return dict(success=True, result=str(state))
    executor = StreamingToolExecutor(dispatch, None, None)
    read = ('r', 'get_network_structure', {}, {})
    write = ('w', 'create_nodes_batch', {}, {})
    if same_round:
        executor.execute_round([read])
        outcome = executor.execute_round([write, read])
    else:
        executor.execute_round([read, write])
        outcome = executor.execute_round([read])
    assert not outcome['dedup_flags'][-1]
    assert 'box' in outcome['results_ordered'][-1]['result']


def test_partial_creation_cards_detect_edits_and_allow_safe_undo(scene):
    from tests.test_import_smoke import _install_qt_stubs
    _install_qt_stubs()
    from houdini_agent.ui.tool_result_mixin import ToolResultMixin
    mcp, nodes = scene
    def build(plan):
        plan['_undo_nodes'].extend(dict(path=p, session_id=n.sessionId()) for p, n in nodes.items())
        return False, 'partial\n  - [box] size'
    mcp.create_network = build
    result = mcp._tool_create_nodes_batch({'nodes':[{'type':'box'}]})
    assert result['partial'] and not result['success'] and not result['replay_safe']
    assert result['verification']['created_paths'] == list(nodes)
    panel = ToolResultMixin()
    panel._refresh_node_context = panel._show_toast = Mock()
    panel._auto_optimize = False
    panel._agent_response = panel._batch_bar = panel._batch_count_label = Mock()
    panel._navigate_to_node = panel._collect_node_paths_from_tool = Mock()
    panel._addStatus = panel._scroll_agent_to_bottom = Mock()
    panel._pending_ops = []
    panel._emit_node_operation = panel._on_add_node_operation
    with patch('houdini_agent.ui.tool_result_mixin.invoke_on_main'), patch(
            'houdini_agent.ui.tool_result_mixin.NodeOperationLabel', return_value=Mock(_decided=False)):
        panel._add_tool_result('create_nodes_batch', result)
    entry, = panel._pending_ops
    a, b, c = nodes.values()
    wire = Mock()
    wire.inputNode.return_value = a
    wire.outputNode.return_value = c
    wire.inputIndex.return_value = wire.outputIndex.return_value = 0
    a.outputConnections.return_value = c.inputConnections.return_value = (wire,)
    assert not panel._undo_operation_card(*entry)
    a.outputConnections.return_value = c.inputConnections.return_value = ()
    for flag in (b.isBypassed, b.isDisplayFlagSet, b.isRenderFlagSet):
        flag.return_value = True
        assert not panel._undo_operation_card(*entry)
        flag.return_value = False
    for node in nodes.values():
        node.destroy.assert_not_called()
    assert panel._undo_operation_card(*entry)
    for node in nodes.values():
        node.destroy.assert_called_once()

@pytest.mark.parametrize('tool,success', [('create_nodes_batch', False), ('batch_set_parameters', True)])
def test_partial_replay_blocked_even_after_scene_read(tool, success):
    from houdini_agent.core.harness_engine import GovernedToolExecutor, HarnessRuntimeState, ToolPolicyDecision
    state = HarnessRuntimeState()
    policy = Mock()
    policy.decide.return_value = ToolPolicyDecision(action="allow")
    policy.policy.data = {}
    calls = []

    def invoke(name, args, confirmed):
        calls.append(name)
        if len(calls) == 1:
            return dict(success=success, partial=True, error='incomplete')
        return dict(success=True)

    def execute(name, args):
        owner = GovernedToolExecutor(policy, invoke, audit=lambda r: None,
                                     partial_batches=state.partial_batches,
                                     execution_failures=state.execution_failures)
        return owner.execute(name, args, {})

    original = {'nodes': [{'type': 'box'}]} if not success else {'node_paths': ['/a', '/b']}
    rest = {'nodes': [{'type': 'null'}]} if not success else {'node_paths': ['/b']}
    assert execute(tool, original)['partial']
    assert execute(tool, rest)['error_code'] == 'partial_batch_recheck_required'
    execute('search_local_doc', {})
    assert not execute(tool, rest)['success']
    execute('get_network_structure', {})
    assert execute(tool, original)['error_code'] == 'partial_batch_replay'
    assert execute(tool, rest)['success']
    assert calls == [tool, 'search_local_doc', 'get_network_structure', tool]


def test_large_partial_retains_private_card_outside_model_archive(tmp_path):
    from houdini_agent.core.tool_result_store import ToolResultStore
    store = ToolResultStore(tmp_path, 'session-a', threshold=10)
    compact = store.archive_if_large('create_nodes_batch', dict(
        success=False, partial=True, replay_safe=False, error='bad parameter',
        _undo_snapshot={'private': 'card-only'}))
    assert compact['partial'] and not compact['replay_safe']
    assert compact['_undo_snapshot']['private'] == 'card-only'
    assert 'card-only' not in store.read(compact['result_ref'])['content']


def test_partial_receipt_cannot_be_mistaken_for_a_complete_change():
    from houdini_agent.core.houdini_main_thread_executor import HoudiniMainThreadExecutor
    executor = HoudiniMainThreadExecutor(None, None, None)
    receipt = executor._create_receipt(1, 'batch_set_parameters', 1)
    executor.attach_result(1, dict(success=True, partial=True))
    status = executor.get_operation_status(receipt['operation_id'])
    assert status['error_code'] == 'partial_batch' and status['success'] is False
    assert status['state'] != 'completed'


def test_partial_creation_without_undo_credentials_still_requires_review(scene):
    mcp, _ = scene

    def create(plan):
        plan['_partial_paths'] = ['/obj/geo1/box1']
        return False, 'incomplete'

    mcp.create_network = create
    result = mcp._tool_create_nodes_batch({'nodes': [{'type': 'box'}]})
    assert result['partial'] and not result['replay_safe']
    assert result['verification']['created_paths'] == ['/obj/geo1/box1']
    assert '_undo_snapshot' not in result
