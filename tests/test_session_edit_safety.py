"""Regression coverage for transient session state, image sends and undo conflicts."""
import sys
import unittest
from unittest.mock import Mock, patch

from tests.test_import_smoke import _install_qt_stubs, _install_thirdparty_stubs

_install_thirdparty_stubs()
_install_qt_stubs()

from houdini_agent.ui.ai_tab import AITab
from houdini_agent.utils.mcp.client import HoudiniMCP


def panel():
    p = object.__new__(AITab)
    p._session_id, p._agent_session_id = 'A', None
    p._sessions = {k: dict(scroll_area=Mock(), chat_container=Mock(), chat_layout=Mock(),
                           todo_list=Mock(), conversation_history=[]) for k in ('A', 'B')}
    p._pending_ops, p._pending_images = [], []
    p._session_node_map, p._session_agent_created_paths = {}, set()
    p._session_created_at, p._context_summary, p._token_stats = 'today', '', {}
    p._conversation_history = p._sessions['A']['conversation_history']
    p._current_response = p._agent_response = None
    p._streaming_preview = None
    p.session_tabs, p.session_stack = Mock(), Mock()
    p.session_tabs.tabData.side_effect = ['A','B'].__getitem__
    p.input_edit = Mock()
    p.input_edit.document.return_value.characterCount.return_value = 1
    p.input_edit.value = 'draft A'
    p.input_edit.toPlainText.side_effect = lambda: p.input_edit.value
    p.input_edit.setPlainText.side_effect = lambda text: setattr(p.input_edit, 'value', text)
    p.input_edit.clear.side_effect = lambda: setattr(p.input_edit, 'value', '')
    p._batch_bar, p._batch_count_label = Mock(), Mock()
    p.image_preview_layout, p.image_preview_container = Mock(), Mock()
    p.image_preview_layout.count.return_value = 1
    p._rebuild_image_preview = Mock()
    p._refresh_image_warning = Mock()
    for name in ('_update_run_buttons', '_update_context_stats', '_restore_plan_projection',
                 '_refresh_node_context', '_show_toast', '_fire_session_hook', '_auto_rename_tab',
                 '_start_agent_run', '_add_user_message', '_scroll_agent_to_bottom'):
        setattr(p, name, Mock())
    p._current_provider, p.client, p.model_combo = Mock(), Mock(), Mock()
    p._process_urls_in_text = lambda text: text
    p._current_model_supports_vision = Mock(return_value=False)
    return p


class SessionEditTests(unittest.TestCase):
    def test_drafts_images_operations_and_node_ownership_round_trip(self):
        p = panel()
        p._pending_images.append(('AA==', 'image/png', None))
        p._pending_ops.append((Mock(_decided=False), 'create', ['/a'], None))
        p._session_node_map['a'] = {'/a'}
        p._session_agent_created_paths.add('/a')
        p._switch_session(1)
        self.assertEqual((p.input_edit.value, p._pending_images, p._pending_ops), ('', [], []))
        self.assertFalse(p._session_node_map or p._session_agent_created_paths)
        p.input_edit.value = 'draft B'
        p._switch_session(0)
        self.assertEqual(p.input_edit.value, 'draft A')
        self.assertEqual(len(p._pending_images), 1)
        self.assertEqual(len(p._pending_ops), 1)
        self.assertEqual(p._session_agent_created_paths, {'/a'})
        p._switch_session(1)
        self.assertEqual(p.input_edit.value, 'draft B')

    def test_background_card_returns_to_owner_even_after_run_finishes(self):
        p = panel()
        p._agent_session_id = 'A'
        p._agent_response = Mock()
        p._addNodeOperation = Mock()
        p._switch_session(1)
        p._emit_node_operation('set_node_parameter', {'_undo_snapshot': {
            'node_path':'/a', 'param_name':'size', 'old_value':1, 'new_value':2,
            'session_id':5, 'old_raw':['1'], 'new_raw':['2']}})
        p._sessions['A']['current_response'] = p._agent_response
        p._agent_session_id = p._agent_response = None
        p._current_response = Mock()
        with patch('houdini_agent.ui.tool_result_mixin.NodeOperationLabel',
                   return_value=Mock(_decided=False)):
            p._on_add_node_operation()
        self.assertEqual(p._pending_ops, [])
        p._current_response.details_layout.addWidget.assert_not_called()
        p._switch_session(0)
        self.assertEqual(len(p._pending_ops), 1)
        self.assertEqual(p.input_edit.value, 'draft A')

    def test_text_only_preserves_attachment_until_explicit_choice(self):
        p = panel()
        p._pending_images = [('AA==', 'image/png', None)]
        p._on_send()
        p._refresh_image_warning.assert_called_once()
        self.assertEqual(p.input_edit.value, 'draft A')
        self.assertEqual(len(p._pending_images), 1)
        self.assertEqual(p._conversation_history, [])
        p._start_agent_run.assert_not_called()
        p._on_send(text_only=True)
        self.assertEqual(p._conversation_history, [{'role':'user', 'content':'draft A'}])
        self.assertEqual(len(p._pending_images), 1)
        p._current_model_supports_vision.return_value = True
        p.input_edit.value = 'image'
        p._on_send()
        self.assertEqual(p._conversation_history[-1]['content'][1]['type'], 'image_url')
        self.assertEqual(p._pending_images, [])

    def test_undo_rejects_later_edit_replacement_and_keyframes(self):
        p = panel()
        host, node, parm = Mock(), Mock(), Mock()
        host.node.return_value, node.parm.return_value = node, parm
        node.sessionId.return_value = 17
        parm.keyframes.return_value = ()
        parm.expression.side_effect = RuntimeError('not an expression')
        parm.getReferencedParm.return_value = parm
        parm.eval.side_effect = lambda: parm.value
        parm.rawValue.side_effect = lambda: str(parm.value)
        parm.set.side_effect = lambda value, **kw: setattr(parm, 'value', value)
        parm.value = 1
        with patch.dict(sys.modules, hou=host), patch('houdini_agent.utils.mcp.client.hou', host):
            ok, msg, snapshot = object.__new__(HoudiniMCP).set_parameter('/a', 'size', 2)
            self.assertTrue(ok, msg)
            card = Mock(_decided=False)
            undo = lambda: p._undo_operation_card(card, 'modify', ['/a'], snapshot)
            parm.value = 9
            self.assertFalse(undo())
            self.assertEqual(parm.value, 9)
            parm.value = 2
            node.sessionId.return_value = 18
            self.assertFalse(undo())
            node.sessionId.return_value = 17
            parm.keyframes.return_value = (object(),)
            self.assertFalse(undo())
            card.mark_undone.assert_not_called()
            parm.keyframes.return_value = ()
            self.assertTrue(undo())
            self.assertEqual(parm.value, 1)

    def test_missing_snapshots_never_use_global_undo_or_path_only_delete(self):
        p, host = panel(), Mock()
        with patch.dict(sys.modules, hou=host):
            for kind in ('delete', 'create', 'modify'):
                self.assertFalse(p._undo_node_operation(kind, ['/a'], None))
        host.undos.performUndo.assert_not_called()
        host.node.return_value.destroy.assert_not_called()

    def test_attachment_encoding_failure_preserves_full_draft(self):
        p = panel()
        p._current_model_supports_vision.return_value = True
        p._pending_images = [('', 'image/png', None)]
        p._on_send()
        p._show_toast.assert_called_once()
        self.assertEqual(p.input_edit.value, 'draft A')
        self.assertEqual(len(p._pending_images), 1)
        self.assertEqual(p._conversation_history, [])
        p._start_agent_run.assert_not_called()

    def test_drop_into_text_only_model_still_queues_image(self):
        p = panel()
        image = Mock()
        image.width.return_value = image.height.return_value = 32
        image.hasAlphaChannel.return_value = True
        p._encode_image_within_limit = Mock(return_value=(b'abc', 'image/png'))
        p._add_pending_image = Mock()
        p._on_image_dropped(image)
        p._add_pending_image.assert_called_once_with('YWJj', 'image/png')
        p._start_agent_run.assert_not_called()

    def test_deleted_node_cannot_overwrite_rewired_or_replaced_destination(self):
        from houdini_agent.utils.undo_guard import deletion_guard
        p = panel()
        host, parent, upstream, dest, wire = (Mock() for _ in range(5))
        host.node.side_effect = {'/obj': parent, '/obj/in': upstream, '/obj/out': dest}.get
        parent.sessionId.return_value = 7
        upstream.sessionId.return_value = 8
        dest.sessionId.return_value = 9
        dest.inputConnections.return_value = (wire,)
        wire.inputIndex.return_value = 0
        wire.inputNode.return_value = upstream
        wire.outputIndex.return_value = 1
        snap = dict(parent_path='/obj', node_name='a', input_connections=[],
                    output_connections=[dict(dest_path='/obj/out', dest_input_index=0)])
        snap['guard'] = deletion_guard(host, parent, snap)
        p._restore_node_from_snapshot = Mock()
        p._restore_node_from_snapshot.return_value.path.return_value = '/obj/a'
        with patch.dict(sys.modules, hou=host):
            wire.outputIndex.return_value = 0
            self.assertFalse(p._undo_node_operation('delete', ['/obj/a'], snap))
            wire.outputIndex.return_value = 1
            dest.sessionId.return_value = 10
            self.assertFalse(p._undo_node_operation('delete', ['/obj/a'], snap))
            p._restore_node_from_snapshot.assert_not_called()
            dest.sessionId.return_value = 9
            self.assertTrue(p._undo_node_operation('delete', ['/obj/a'], snap))

    def test_batch_stops_at_conflict_without_undoing_earlier_changes(self):
        p = panel()
        first, second, last = (Mock(_decided=False) for _ in range(3))
        last.mark_undone.side_effect = lambda: setattr(last, '_decided', True)
        p._pending_ops = [(c, 'modify', ['/a'], {}) for c in (first, second, last)]
        p._undo_node_operation = Mock(side_effect=[True, False])
        p._undo_all_ops()
        self.assertEqual([entry[0] for entry in p._pending_ops], [first, second])
        first.mark_undone.assert_not_called()
        second.mark_undone.assert_not_called()
        last.mark_undone.assert_called_once()

    def test_direct_cleanup_tracks_only_created_fx_paths(self):
        p = panel()
        p._track_agent_created_paths("build_fx_branch", {
            "success": True, "verification": {"created_paths": ["/obj/fx/new"], "reused_paths": ["/obj/fx/old"]}})
        self.assertEqual(p._session_agent_created_paths, {"/obj/fx/new"})
        p._track_agent_created_paths("rename_node", {
            "success": True, "verification": {"old_path": "/obj/fx", "new_path": "/obj/look"}})
        self.assertEqual(p._session_agent_created_paths, {"/obj/look/new"})
        p._after_tool_result("delete_node", {"success": True}, {"node_path": "/obj/look/new"})
        self.assertFalse(p._session_agent_created_paths)

    def test_background_paths_and_tool_policy_stay_with_origin(self):
        p = panel()
        p._agent_session_id = 'A'
        p._agent_created_paths = p._session_agent_created_paths
        p._agent_node_map = p._session_node_map
        p._switch_session(1)
        result = {'success': True, '_node_changes': {'created': [{'path': '/obj/box1'}]}}
        p._track_agent_created_paths('create_node', result)
        p._collect_node_paths_from_tool(result)
        self.assertEqual(p._active_created_paths(), {'/obj/box1'})
        self.assertFalse(p._session_node_map or p._session_agent_created_paths)
        p._switch_session(0)
        self.assertEqual(p._session_node_map['box1'], {'/obj/box1'})
        self.assertEqual(p._session_agent_created_paths, {'/obj/box1'})
