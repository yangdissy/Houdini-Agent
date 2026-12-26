"""Late terminal events and update mode ownership on panel close."""
import queue
from unittest import TestCase, mock

from tests.test_import_smoke import _install_qt_stubs, _install_thirdparty_stubs

_install_thirdparty_stubs()
_install_qt_stubs()

from houdini_agent.core.runtime_state_mixin import RuntimeStateMixin
from houdini_agent.core.houdini_main_thread_executor import HoudiniMainThreadExecutor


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
