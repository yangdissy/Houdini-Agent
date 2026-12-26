"""Late terminal events and update mode ownership on panel close."""
import queue
from unittest import TestCase, mock

from tests.test_import_smoke import _install_qt_stubs, _install_thirdparty_stubs

_install_thirdparty_stubs()
_install_qt_stubs()

from houdini_agent.core.runtime_state_mixin import RuntimeStateMixin
from houdini_agent.core.cache_mixin import _idle_tab_label
from houdini_agent.core.diagnostics_mixin import DiagnosticsMixin
from houdini_agent.core.houdini_main_thread_executor import HoudiniMainThreadExecutor, OPERATION_ID_KEY


def running_tab():
    tab = RuntimeStateMixin()
    tab._ai_tab_active = tab._is_running = True
    tab._agent_session_id = 'session'
    tab._harness_state = mock.Mock(run_id='active')
    tab._pre_agent_update_mode = 'snapshot'
    tab._restore_update_mode = mock.Mock()
    tab._auto_save_timer = mock.Mock()
    tab.client = mock.Mock()
    tab._houdini_main_thread_executor = HoudiniMainThreadExecutor(
        emit_tool_request=mock.Mock(), emit_batch_request=mock.Mock(), result_queue=queue.Queue())
    return tab


class ChatPanelLifecycleTest(TestCase):
    def test_close_during_main_thread_execution_leaves_result_unknown_until_return(self):
        executor = HoudiniMainThreadExecutor(mock.Mock(), mock.Mock(), queue.Queue())
        ref = executor._create_receipt(1, 'create_node', 1)['operation_id']
        executor._active_operation_id = 1
        executor._update_receipt(1, state='running')

        def close_during_call(*args):
            executor.shutdown()
            return {'success': False, 'error': 'late error'}

        result = executor.run_in_main_thread(
            'create_node', {}, close_during_call, mock.Mock(), mock.Mock(), mock.Mock(),
            mock.Mock(), {'create_node'}, str)
        receipt = executor.get_operation_status(ref)
        self.assertEqual(receipt['state'], 'abandoned')
        self.assertEqual(receipt['execution_stage'], 'started')
        self.assertIsNone(receipt['success'])
        self.assertIsNone(receipt['thread_still_running'])
        self.assertFalse(receipt['result_available'])
        executor.attach_result(1, result)
        late = executor.get_operation_status(ref)
        self.assertEqual(late['state'], 'failed')
        self.assertEqual(late['execution_stage'], 'finished')
        self.assertEqual(late['error_detail'], 'late error')

    def test_shutdown_only_marks_matching_pending_request_as_cancelled(self):
        pending = queue.Queue()
        events = []
        executor = HoudiniMainThreadExecutor(
            mock.Mock(), mock.Mock(), queue.Queue(), pending_requests=pending,
            record_event=events.append)
        ids = {}
        for i in range(1, 5):
            ids[i] = executor._create_receipt(i, 'create_node', 1)['operation_id']
            executor._update_receipt(i, state='running')
        pending.put(('create_node', {OPERATION_ID_KEY: 1}))
        executor.attach_result(3, {'success': True})
        executor.attach_result(4, {'success': False, 'error': 'original failure'})

        def get(i):
            return executor.get_operation_status(ids[i])

        known = get(3), get(4)
        executor.shutdown()
        cancelled, unknown = get(1), get(2)
        self.assertEqual((cancelled['state'], cancelled['execution_stage'], cancelled['success']),
                         ('failed', 'not_started', False))
        self.assertEqual(cancelled['error_code'], 'cancelled_before_start')
        self.assertEqual(unknown['state'], 'abandoned')
        self.assertIsNone(unknown['success'])
        self.assertIsNone(unknown['thread_still_running'])
        self.assertEqual(unknown['scene_consistency'], 'unknown')
        self.assertEqual((get(3), get(4)), known)
        self.assertEqual(pending.qsize(), 1)
        for receipt in (cancelled, unknown):
            last = [e for e in events if e.get('operation_id') == receipt['operation_id']][-1]
            restored = DiagnosticsMixin._project_interrupted_receipt(
                DiagnosticsMixin._operation_receipt_from_row(last))
            self.assertEqual(restored['state'], receipt['state'])
            self.assertEqual(restored['execution_stage'], receipt['execution_stage'])
            self.assertEqual(restored['wait_status'], 'owner_shutdown')
        executor.attach_result(1, {'success': True})
        self.assertEqual(get(1), cancelled)
        executor._update_receipt(2, state='running')
        self.assertEqual(get(2), unknown)
        executor.attach_result(2, {'success': True})
        self.assertEqual(get(2)['state'], 'completed')
        self.assertEqual(get(2)['execution_stage'], 'finished')

    def test_old_owner_shutdown_is_not_proof_of_cancellation(self):
        legacy = dict(state='running', wait_status='owner_shutdown', thread_still_running=False)
        restored = DiagnosticsMixin._project_interrupted_receipt(legacy)
        self.assertEqual(restored['state'], 'abandoned')
        self.assertEqual(restored['wait_status'], 'owner_shutdown')
        self.assertEqual(restored['execution_stage'], 'unknown')
        self.assertIsNone(restored['success'])
        self.assertIsNone(restored['thread_still_running'])
        self.assertEqual(legacy['state'], 'running')

    def test_restored_label_drops_only_the_running_indicator(self):
        label = '测试 ● 标题'
        self.assertEqual(_idle_tab_label(RuntimeStateMixin._TAB_RUNNING_PREFIX + label), label)
        self.assertEqual(_idle_tab_label(label), label)

    def test_close_cancels_and_discards_already_queued_completion(self):
        tab = running_tab()
        tab._pending_terminal_events = queue.Queue()
        tab._pending_terminal_events.put(('active', 'completed', {}))
        tab._on_agent_done = mock.Mock()
        tab.cleanup()
        tab._on_agent_finished()
        tab.client.request_stop.assert_called_once()
        tab._auto_save_timer.stop.assert_called_once()
        self.assertTrue(tab._houdini_main_thread_executor.is_shutdown())
        self.assertTrue(tab._discard_run_output)
        self.assertFalse(tab._is_running)
        tab._on_agent_done.assert_not_called()
        tab.cleanup()
        tab._restore_update_mode.assert_called_once()

    def test_close_preserves_uncertain_host_state(self):
        tab = running_tab()
        tab._houdini_main_thread_executor._blocked = True
        tab.cleanup()
        tab._restore_update_mode.assert_not_called()
        self.assertEqual(tab._pre_agent_update_mode, 'snapshot')
        self.assertTrue(tab._houdini_main_thread_executor.is_shutdown())
