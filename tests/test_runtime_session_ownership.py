# -*- coding: utf-8 -*-
"""Agent runtime session ownership tests."""

import unittest

from tests.test_import_smoke import _install_qt_stubs, _install_thirdparty_stubs


_install_thirdparty_stubs()
_install_qt_stubs()

from houdini_agent.core.runtime_state_mixin import RuntimeStateMixin


class _Signal:
    def connect(self, callback):
        self.callback = callback

    def emit(self, *args):
        pass


class _Timer:
    def __init__(self, parent=None):
        self.timeout = _Signal()

    def start(self, interval):
        pass

    def stop(self):
        pass


class _Response:
    def __init__(self):
        self.finalized = False
        self.statuses = []
        self.warning = None

    def finalize(self):
        self.finalized = True

    def add_status(self, status):
        self.statuses.append(status)

    def show_warning(self, text):
        self.warning = text


class _Client:
    def reset_stop(self):
        pass


class _Combo:
    def currentText(self):
        return "test-model"


class _Runtime(RuntimeStateMixin):
    def __init__(self):
        history_a = [{"role": "user", "content": "from A"}]
        history_b = [{"role": "user", "content": "from B"}]
        stats_a = self._stats()
        stats_b = self._stats()
        response_a = _Response()
        response_b = _Response()
        self._sessions = {
            "A": {
                "conversation_history": history_a,
                "token_stats": stats_a,
                "current_response": response_a,
                "todo_list": object(),
            },
            "B": {
                "conversation_history": history_b,
                "token_stats": stats_b,
                "current_response": response_b,
                "todo_list": object(),
            },
        }
        self._session_id = "A"
        self._conversation_history = history_a
        self._token_stats = stats_a
        self._current_response = response_a
        self.todo_list = self._sessions["A"]["todo_list"]
        self.scroll_area = object()
        self.chat_layout = object()
        self.client = _Client()
        self.model_combo = _Combo()
        self._thinking_timer = _Timer()
        self.thinking_bar = object()
        self._memory_initialized = False
        self._pending_memory_reinforcement = None
        self._auto_save_cache = False
        self._main_thread_busy = False
        self._output_buffer = ""
        self._content_buffer = ""
        self._current_response_text = ""
        self._current_thinking_text = ""
        self._hideToolStatus = _Signal()
        self._addStatus = _Signal()
        self._selection_stop_triggered = False
        self._pending_user_switch = None
        self.title_calls = []

    @staticmethod
    def _stats():
        return {
            "input_tokens": 0,
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "cache_read": 0,
            "cache_write": 0,
            "total_tokens": 0,
            "requests": 0,
            "estimated_cost": 0.0,
        }

    def switch_to_b(self):
        state = self._sessions["B"]
        self._session_id = "B"
        self._conversation_history = state["conversation_history"]
        self._token_stats = state["token_stats"]
        self._current_response = state["current_response"]
        self.todo_list = state["todo_list"]
        self.scroll_area = object()
        self.chat_layout = object()

    def _updateThinkingTime(self):
        pass

    def _start_input_glow(self):
        pass

    def _stop_input_glow(self):
        pass

    def _stop_active_aurora(self):
        pass

    def _start_selection_watch(self):
        pass

    def _stop_selection_watch(self):
        pass

    def _update_run_buttons(self):
        pass

    def _restore_update_mode(self):
        pass

    def _fire_session_hook(self, name, session_id):
        pass

    def _finish_thinking_stream(self):
        pass

    def _strip_fake_tool_results(self, content):
        return content

    def _manage_context(self):
        pass

    def _append_session_diagnostics_records(self, rows, session_id=None):
        pass

    def _update_context_stats(self):
        pass

    def _update_token_stats_display(self):
        pass

    def _maybe_generate_title(self, session_id, history):
        self.title_calls.append((session_id, history))


class RuntimeSessionOwnershipTest(unittest.TestCase):
    def test_background_compression_finishes_in_origin_session(self):
        from unittest import mock
        from houdini_agent.core.context_manager_mixin import ContextManagerMixin
        from houdini_agent.utils.token_optimizer import CompressionStrategy, TokenOptimizer

        class Tab(_Runtime):
            _manage_context = ContextManagerMixin._manage_context
            _insert_compression_notice = ContextManagerMixin._insert_compression_notice

        tab = Tab()
        origin_layout = tab.chat_layout = mock.Mock()
        tab._context_summary = 'summary-A'
        tab._conversation_history.clear()
        for index in range(5):
            tab._conversation_history.extend([
                {'role': 'user', 'content': 'A-question-%d ' % index + ('long text ' * 1300 if not index else '')},
                {'role': 'assistant', 'content': 'answer'}])
        tab._auto_optimize = tab._agent_mode = True
        tab._plan_mode = False
        tab._optimization_strategy = CompressionStrategy.BALANCED
        tab._get_current_context_limit = lambda: 16000
        tab.token_optimizer = TokenOptimizer()
        tab.token_optimizer.calculate_message_tokens = lambda msgs: 2 * sum(len(msg['content']) for msg in msgs)
        with mock.patch('houdini_agent.core.runtime_state_mixin.QtCore.QTimer', _Timer), mock.patch(
                'houdini_agent.ui.cursor_chat_widgets.StatusLine') as label:
            tab._set_running(True)
            tab._last_agent_params = {'context_limit': 16000}
            tab.switch_to_b()
            tab._get_current_context_limit = lambda: 500000
            tab._context_summary = 'summary-B'
            tab._pending_terminal_events.put((tab._harness_state.run_id, 'completed', {'final_content': 'done'}))
            tab._on_agent_finished()
        self.assertIsNone(tab._agent_session_id)
        origin_layout.insertWidget.assert_called_once_with(0, label.return_value)
        self.assertEqual(tab._context_summary, 'summary-B')
        summary = tab._sessions['A']['context_summary']
        self.assertIn('summary-A', summary)
        self.assertIn('A-question', summary)
        self.assertNotIn('summary-B', summary)
        self.assertLess(len(tab._sessions['A']['conversation_history']), 10)

    def test_terminal_maintenance_error_releases_run(self):
        from unittest import mock

        tab = _Runtime()
        tab._manage_context = mock.Mock(side_effect=RuntimeError('context maintenance failed'))
        with mock.patch('houdini_agent.core.runtime_state_mixin.QtCore.QTimer', _Timer):
            tab._set_running(True)
            tab._pending_terminal_events.put((tab._harness_state.run_id, 'completed', {'final_content': 'done'}))
            with self.assertLogs('houdini_agent.core.runtime_state_mixin', level='ERROR'):
                tab._on_agent_finished()
        self.assertFalse(tab._is_running)
        self.assertIsNone(tab._agent_session_id)
        self.assertEqual(tab._sessions['A']['conversation_history'][-1]['content'], 'done')

    def test_host_recovery_failure_blocks_every_launch_path(self):
        from unittest import mock
        from houdini_agent.core.plan_mixin import PlanMixin
        from houdini_agent.core.send_orchestrator_mixin import SendOrchestratorMixin

        runtime = _Runtime()
        runtime._restore_update_mode = lambda: False
        runtime.input_edit = mock.Mock()
        runtime.input_edit.toPlainText.return_value = 'unsent'
        with mock.patch('houdini_agent.core.runtime_state_mixin.QtCore.QTimer', _Timer), mock.patch(
                'houdini_agent.core.runtime_state_mixin.QtWidgets.QMessageBox.warning') as warning:
            runtime._set_running(True)
            runtime._on_agent_error('tool failed')
            self.assertIsNone(runtime._agent_session_id)
            SendOrchestratorMixin._on_send(runtime)
            SendOrchestratorMixin._retry_last_request(runtime)
            PlanMixin._on_plan_confirmed(runtime, {})
            SendOrchestratorMixin._start_agent_run(runtime)
        warning.assert_called_once()
        runtime.input_edit.clear.assert_not_called()
        self.assertEqual(runtime._conversation_history[-1]['content'], '[Error] tool failed')

    def test_host_recovery_exception_remains_closed_after_terminal_cleanup(self):
        from unittest import mock
        from houdini_agent.core.runtime_state_mixin import run_admission_closed

        tab = _Runtime()
        tab._restore_update_mode = mock.Mock(side_effect=RuntimeError('host unavailable'))
        with mock.patch('houdini_agent.core.runtime_state_mixin.QtCore.QTimer', _Timer), mock.patch(
                'houdini_agent.core.runtime_state_mixin.QtWidgets.QMessageBox.warning') as warning:
            tab._set_running(True)
            tab._pending_terminal_events.put((tab._harness_state.run_id, 'stopped', None))
            with self.assertLogs('houdini_agent.core.runtime_state_mixin', level='ERROR'):
                tab._on_agent_finished()
        warning.assert_called_once()
        self.assertIsNone(tab._agent_session_id)
        self.assertTrue(run_admission_closed(tab))

    def test_stream_stop_is_audited_before_ui_even_when_end_audit_fails(self):
        from unittest import mock
        from houdini_agent.core.send_orchestrator_mixin import SendOrchestratorMixin

        runtime = _Runtime()
        with mock.patch('houdini_agent.core.runtime_state_mixin.QtCore.QTimer', _Timer):
            runtime._set_running(True)
        runtime._cached_prompt_no_think = 'system'
        runtime._get_personality_injection = runtime._get_user_rules_injection = lambda: ''
        runtime._build_manual_mode_directive = lambda **kwargs: ''
        runtime._fix_message_alternation = lambda messages: messages
        runtime._get_context_reminder = lambda: ''
        runtime._select_agent_tools_for_message = lambda *args, **kwargs: []
        runtime._auto_optimize = False
        runtime._SILENT_TOOLS = frozenset()
        runtime._showGenerating = mock.Mock()
        runtime.token_optimizer = mock.Mock()
        runtime.token_optimizer.calculate_message_tokens.return_value = 10
        runtime.client = mock.Mock()
        runtime.client.is_stop_requested.return_value = False
        runtime.client.chat_stream.return_value = iter([{'type': 'stopped'}])
        events = []

        def record(rows, session_id):
            entry = rows[0]
            events.append((entry['event_type'], session_id, entry.get('outcome')))
            if entry['event_type'] == 'run_end':
                raise OSError('disk unavailable')

        runtime._append_session_diagnostics_records = record
        runtime._agentFinished = mock.Mock()
        runtime._agentFinished.emit.side_effect = runtime._on_agent_finished
        SendOrchestratorMixin._run_agent(runtime, dict(provider='test', model='test', use_agent=False,
            use_web=False, use_think=False, context_limit=16000))
        self.assertEqual(events[-1], ('run_end', 'A', 'stopped'))
        self.assertTrue(runtime._harness_state.audit_state['degraded'])
        runtime._agentFinished.emit.assert_called_once_with()
        self.assertIsNone(runtime._agent_session_id)
        self.assertEqual(runtime._conversation_history[-1]['content'], '[Stopped by user]')

    def test_terminal_wakeup_ignores_old_run_in_same_session(self):
        from unittest import mock

        runtime = _Runtime()
        with mock.patch('houdini_agent.core.runtime_state_mixin.QtCore.QTimer', _Timer):
            runtime._set_running(True)
            previous = runtime._harness_state.run_id
            runtime._pending_terminal_events.put((previous, 'stopped', None))
            runtime._on_agent_finished()
            runtime._set_running(True)
            current = runtime._harness_state.run_id
            self.assertNotEqual(previous, current)
            runtime._pending_terminal_events.put((previous, 'failed', 'late failure'))
            runtime._on_agent_finished()
            self.assertEqual(runtime._agent_session_id, 'A')
            runtime._pending_terminal_events.put((current, 'completed', {'final_content': 'new answer'}))
            runtime._on_agent_finished()
            runtime._on_agent_finished()
        self.assertIsNone(runtime._agent_session_id)
        self.assertEqual(runtime._conversation_history[-1]['content'], 'new answer')
        self.assertEqual(len(runtime.title_calls), 1)

    def test_discarded_stream_does_not_render_on_visible_session(self):
        from unittest import mock
        from houdini_agent.core.streaming_parser import StreamingParserMixin
        from houdini_agent.ui.tool_result_mixin import ToolResultMixin

        runtime = _Runtime()
        runtime.switch_to_b()
        runtime._discard_run_output = True
        runtime._agent_response = None
        runtime._current_response = mock.Mock()
        runtime._scroll_agent_to_bottom = mock.Mock()
        StreamingParserMixin._on_append_content(runtime, 'late content')
        StreamingParserMixin._on_add_status(runtime, 'late status')
        ToolResultMixin._add_tool_result_ui(runtime, 'tool', 'late result')
        self.assertEqual(runtime._current_response.mock_calls, [])

    def test_clear_keeps_execution_owned_until_stop_without_reviving_history(self):
        from unittest import mock
        from houdini_agent.core.send_orchestrator_mixin import SendOrchestratorMixin
        from houdini_agent.ui.action_commands_mixin import ActionCommandsMixin

        runtime = _Runtime()
        runtime.client = mock.Mock()
        runtime._pending_ops = []
        runtime._batch_bar = runtime.chat_container = mock.Mock()
        runtime._session_node_map = {}
        runtime._session_agent_created_paths = set()
        runtime.chat_layout = mock.Mock()
        runtime.chat_layout.count.return_value = 0
        runtime.session_tabs = mock.Mock()
        runtime.session_tabs.count.return_value = 0
        runtime._create_todo_list = mock.Mock()
        runtime._save_current_session_state = lambda: runtime._sessions['A'].update(
            conversation_history=runtime._conversation_history)
        runtime.input_edit = mock.Mock()
        runtime.input_edit.toPlainText.return_value = 'new draft'
        with mock.patch('houdini_agent.core.runtime_state_mixin.QtCore.QTimer', _Timer):
            runtime._set_running(True)
            worker_history = runtime._agent_history
            ActionCommandsMixin._on_clear(runtime)
            self.assertEqual(runtime._agent_session_id, 'A')
            self.assertEqual(worker_history[0]['content'], 'from A')
            SendOrchestratorMixin._on_send(runtime)
            runtime.input_edit.clear.assert_not_called()
            runtime._on_agent_stopped()
        self.assertIsNone(runtime._agent_session_id)
        self.assertEqual(runtime._sessions['A']['conversation_history'], [])
        runtime.input_edit.clear.assert_not_called()
        runtime.client.request_stop.assert_called_once()

    @staticmethod
    def _start_on_a_then_switch_to_b(runtime):
        runtime._set_running(True)
        runtime.switch_to_b()

    def test_agent_completion_after_switch_updates_origin_session_only(self):
        runtime = _Runtime()
        history_a = runtime._sessions["A"]["conversation_history"]
        history_b = list(runtime._sessions["B"]["conversation_history"])
        stats_b = dict(runtime._sessions["B"]["token_stats"])
        response_a = runtime._sessions["A"]["current_response"]
        response_b = runtime._sessions["B"]["current_response"]

        with unittest.mock.patch(
                "houdini_agent.core.runtime_state_mixin.QtCore.QTimer", _Timer):
            self._start_on_a_then_switch_to_b(runtime)
            runtime._on_agent_done({
                "ok": True,
                "final_content": "answer for A",
                "tool_calls_history": [],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "total_tokens": 15,
                },
            })

        self.assertIs(runtime._sessions["A"]["conversation_history"], history_a)
        self.assertEqual(history_a[-1]["content"], "answer for A")
        self.assertEqual(runtime._sessions["B"]["conversation_history"], history_b)
        self.assertEqual(runtime._sessions["B"]["token_stats"], stats_b)
        self.assertEqual(runtime._sessions["A"]["token_stats"]["total_tokens"], 15)
        self.assertTrue(response_a.finalized)
        self.assertFalse(response_b.finalized)
        self.assertEqual(runtime.title_calls, [("A", history_a)])
        self.assertIsNone(runtime._agent_session_id)
        self.assertEqual(runtime._session_id, "B")

    def test_request_assembled_after_switch_reads_only_origin_history(self):
        from unittest import mock
        from houdini_agent.core.agent_request_assembly import AgentRequest
        from houdini_agent.core.memory_mixin import MemoryMixin
        from houdini_agent.core.send_orchestrator_mixin import SendOrchestratorMixin
        from houdini_agent.utils.token_optimizer import ContextPruneResult

        runtime = _Runtime()
        runtime._context_summary = 'summary of A'
        runtime._ctx_anchor = {'tokens': 123}
        with mock.patch('houdini_agent.core.runtime_state_mixin.QtCore.QTimer', _Timer):
            self._start_on_a_then_switch_to_b(runtime)
        runtime._context_summary = 'summary of B'
        runtime._ctx_anchor = {'tokens': 76543}
        runtime._cached_prompt_no_think = 'system'
        runtime._get_personality_injection = runtime._get_user_rules_injection = lambda: ''
        runtime._build_manual_mode_directive = lambda **kwargs: ''
        runtime._fix_message_alternation = lambda messages: messages
        runtime._auto_rag_retrieve = lambda *args, **kwargs: ''
        runtime._activate_long_term_memory = lambda message, scene_context: MemoryMixin._build_memory_query(runtime, message)
        runtime._get_context_reminder = mock.Mock(return_value='todo snapshot')
        runtime._select_agent_tools_for_message = lambda *args, **kwargs: []
        runtime._auto_optimize = True
        runtime._memory_initialized = True
        runtime._memory_store = None
        runtime._maintain_sleep_memory = mock.Mock()
        runtime._optimization_strategy = 'balanced'
        runtime._SILENT_TOOLS = frozenset()
        runtime._agent_run_limits = lambda: {}
        runtime._pending_memory_reinforcement = {'M1': {'kind': 'semantic', 'record_id': 'recall_a'}}
        runtime.client = mock.Mock()
        runtime.client.is_stop_requested.return_value = False
        runtime.client.agent_loop_auto.side_effect = RuntimeError('stop before provider')
        runtime._agentFinished = mock.Mock()
        runtime.token_optimizer = mock.Mock()
        runtime.token_optimizer.calculate_message_tokens.return_value = 100
        runtime.token_optimizer.should_compress.return_value = (True, None)
        runtime.token_optimizer.budget.automatic_pruning_policy.return_value.target_ratio = 0.75
        optimized = mock.Mock()
        optimized.budget_result.final_tokens = 90
        pruned = AgentRequest(
            messages=[{'role': 'user', 'content': 'Earlier notes:\ncontinue\nfrom A'}],
            tools=[],
            budget_result=ContextPruneResult(removed_rounds=0, final_tokens=90, target_tokens=16000),
            retained_dynamic_sections=frozenset(),
        )
        with mock.patch('houdini_agent.core.send_orchestrator_mixin.finalize_context_request',
                side_effect=[optimized, pruned] * 3) as finalize:
            for _ in range(3):
                SendOrchestratorMixin._run_agent(runtime, dict(provider='test', model='test', use_agent=True,
                    use_web=False, use_think=False, context_limit=16000, user_message='continue'))
        self.assertEqual(runtime._agentFinished.emit.call_count, 3)
        self.assertEqual([runtime._pending_terminal_events.get_nowait() for _ in range(3)],
                 [(runtime._harness_state.run_id, 'failed', 'RuntimeError: stop before provider')] * 3)
        self.assertEqual(runtime.client.agent_loop_auto.call_count, 3)
        self.assertEqual(runtime._get_context_reminder.call_count, 3)
        context = runtime.client.agent_loop_auto.call_args.kwargs['state_context']()
        self.assertEqual(context.splitlines()[0], 'todo snapshot')
        self.assertIn('Host observations', context)
        self.assertNotIn('from B', context)
        self.assertEqual([call.kwargs['initial_actual_tokens'] for call in runtime.client.agent_loop_auto.call_args_list],
                 [123] * 3)
        runtime._maintain_sleep_memory.assert_not_called()
        self.assertIsNone(runtime._pending_memory_reinforcement)
        counted = runtime.token_optimizer.calculate_message_tokens.call_args.args[0]
        self.assertEqual(counted[-1]['role'], 'user')
        self.assertIn('<retrieved_context>\ncontinue\nfrom A\n\n[Context] todo snapshot\n</retrieved_context>', counted[-1]['content'])
        self.assertEqual([call.kwargs['context_limit'] for call in finalize.call_args_list], [12000, 16000] * 3)
        messages = finalize.call_args.args[0].messages()
        contents = [message['content'] for message in messages]
        self.assertIn('from A', contents)
        self.assertIn('continue\nfrom A', contents)
        self.assertIn('summary of A', contents)
        self.assertNotIn('from B', str(contents))
        self.assertNotIn('summary of B', contents)

    def test_compacted_result_only_invalidates_origin_anchor(self):
        from unittest import mock

        tab = _Runtime()
        tab._ctx_anchor = tab._sessions['A']['context_anchor'] = {'tokens': 123}
        with mock.patch('houdini_agent.core.runtime_state_mixin.QtCore.QTimer', _Timer):
            self._start_on_a_then_switch_to_b(tab)
            tab._ctx_anchor = {'tokens': 76543, 'ratio': 1.3}
            tab._on_agent_done({'compacted': True, 'compacted_history': [{'role': 'user', 'content': 'A'}],
                                'final_content': 'answer'})
        self.assertEqual(tab._ctx_anchor, {'tokens': 76543, 'ratio': 1.3})
        self.assertIsNone(tab._sessions['A']['context_anchor'])

    def test_light_sleep_uses_five_completed_answers_from_origin_session(self):
        from unittest import mock
        from houdini_agent.core.memory_mixin import MemoryMixin

        runtime = _Runtime()
        runtime._conversation_history.clear()
        runtime._memory_initialized = True
        runtime._should_reflect_on_result = lambda result: False
        runtime._collect_recent_rounds = MemoryMixin._collect_recent_rounds
        runtime._maintain_sleep_memory = mock.Mock()
        runtime._last_agent_params = {'model': 'test', 'provider': 'test'}
        expected = []
        with mock.patch('houdini_agent.core.runtime_state_mixin.QtCore.QTimer', _Timer):
            for index, (ok, answer) in enumerate([(True, 'one'), (False, 'failed'),
                    (True, ''), (True, 'two'), (True, 'three'), (True, 'four'), (True, 'five')]):
                question = {'role': 'user', 'content': 'question %s' % index}
                runtime._conversation_history.append(question)
                runtime._set_running(True)
                if ok and answer:
                    expected.extend([question, {'role': 'assistant', 'content': answer}])
                if answer == 'five':
                    runtime.switch_to_b()
                    runtime._manage_context = lambda: runtime._agent_history.clear()
                runtime._on_agent_done({'ok': ok, 'final_content': answer})
                if answer != 'five':
                    runtime._maintain_sleep_memory.assert_not_called()
        runtime._maintain_sleep_memory.assert_called_once_with(expected, 'A', 'test', 'test', deep=False)
        self.assertEqual(runtime._sessions['A']['pending_light_rounds'], [])
        self.assertNotIn('pending_light_rounds', runtime._sessions['B'])

    def test_deep_sleep_precedes_only_real_history_changes(self):
        from unittest import mock
        from houdini_agent.core.context_manager_mixin import ContextManagerMixin
        from houdini_agent.utils.reflection import ReflectionModule
        from houdini_agent.utils.token_optimizer import CompressionStrategy, TokenOptimizer

        for case in ('protected', 'tool_summary_only', 'round_prune_with_summary'):
            with self.subTest(case=case):
                runtime = _Runtime()
                history = []
                for _ in range(2 if case == 'protected' else 4):
                    history.extend([{'role': 'user', 'content': 'question'},
                                    {'role': 'assistant', 'content': 'lookup'},
                                    {'role': 'tool', 'content': 'data'}])
                history[0 if case == 'round_prune_with_summary' else 2]['content'] = 'original ' * 1000
                history[1]['content'] = 'unique verified repair'
                history[-2]['content'] = 'retained ' * 1000
                original = [msg.copy() for msg in history]
                runtime._agent_history = history
                runtime._agent_session_id = 'A'
                from houdini_agent.core.session_state import SessionState
                runtime._run_session = SessionState.from_legacy_dict('A', {'conversation_history': history})
                runtime.switch_to_b()
                runtime._auto_optimize = runtime._memory_initialized = True
                runtime._plan_mode = runtime._agent_mode = False
                runtime._context_summary = ''
                runtime._optimization_strategy = CompressionStrategy.BALANCED
                runtime._last_agent_params = {'model': 'test', 'provider': 'test'}
                runtime._get_current_context_limit = lambda: 16000
                runtime.token_optimizer = TokenOptimizer()
                runtime.token_optimizer.calculate_message_tokens = lambda msgs: sum(len(msg['content']) for msg in msgs)
                runtime.client._summarize_tool_content = lambda content, limit: content[:limit]
                runtime._insert_compression_notice = mock.Mock()
                runtime._append_session_diagnostics_records = mock.Mock()
                runtime._maintain_sleep_memory = mock.Mock(side_effect=lambda *args, **kwargs: self.assertEqual(history, original))

                ContextManagerMixin._manage_context(runtime)
                ContextManagerMixin._manage_context(runtime)
                if case == 'protected':
                    runtime._maintain_sleep_memory.assert_not_called()
                    self.assertEqual(history, original)
                else:
                    affected = original[:3 if case == 'tool_summary_only' else 6]
                    runtime._maintain_sleep_memory.assert_called_once_with(affected, 'A', 'test', 'test', deep=True)
                    prompt_text = ReflectionModule._messages_to_text(affected, max_chars=8000)
                    self.assertIn('unique verified repair', prompt_text)
                    self.assertNotIn('retained', prompt_text)
                    self.assertNotEqual(history, original)
                    record = runtime._append_session_diagnostics_records.call_args.args[0][0]
                    self.assertEqual(record['strategy'], case)

    def test_repeated_review_interruption_preserves_original_write_across_tabs_and_saves(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from houdini_agent.core.cache_mixin import CacheMixin, _restore_interruption
        from houdini_agent.core.run_recovery import RunProgress
        from houdini_agent.core.workspace_persistence import load_restore_plan

        pair = [dict(role="assistant", content=None, tool_calls=[dict(id="w", type="function",
                     function=dict(name="create_node", arguments="{}"))]),
                dict(role="tool", tool_call_id="w", content="original receipt")]
        for status in ("executed", "unknown"):
            checkpoint = None
            for review, stopped in ((False, True), (True, False), (True, True)):
                tab = _Runtime()
                origin = tab._sessions["A"]
                if review:
                    tab._conversation_history[:] = history + [dict(role="user", content="read-only review")]
                    _restore_interruption(origin, checkpoint)
                    self.assertTrue(origin["writes_paused"])
                with tempfile.TemporaryDirectory() as tmp, patch(
                        "houdini_agent.core.runtime_state_mixin.QtCore.QTimer", _Timer):
                    tab._cache_dir = Path(tmp)
                    tab._replace_file = CacheMixin._replace_file
                    tab._save_current_session_state = lambda: None
                    tab._auto_save_cache = True
                    tab._save_session_workspace = lambda **kw: CacheMixin._save_session_workspace(
                        tab, use_backup=True, **kw)
                    self._start_on_a_then_switch_to_b(tab)
                    tab._run_progress = RunProgress(review, calls=1, results=1,
                                                    succeeded=int(not review and status == "executed"))
                    if review:
                        self.assertTrue(tab._save_session_workspace())
                        records = {sid: r for sid, _, r in load_restore_plan(Path(tmp)).sessions}
                        self.assertEqual(records["A"].interruption, checkpoint)
                    payload = dict(error="核验未完成", new_messages=[] if review else pair,
                                   write_status="not_started" if review else status)
                    (tab._on_agent_stopped if stopped else tab._on_agent_error)(payload)
                    records = {sid: r for sid, _, r in load_restore_plan(Path(tmp)).sessions}
                self.assertFalse(records["B"].interruption)
                self.assertNotIn("writes_paused", tab._sessions["B"])
                self.assertEqual(records["B"].conversation_history, [dict(role="user", content="from B")])
                history = records["A"].conversation_history
                self.assertEqual(history[1:3], pair)
                if review:
                    self.assertEqual(records["A"].interruption, checkpoint)
                checkpoint = records["A"].interruption
                self.assertEqual(checkpoint["write_status"], status)
                self.assertEqual(origin["recovery"].checkpoint(), checkpoint)

    def test_agent_error_after_switch_updates_origin_session_only(self):
        runtime = _Runtime()
        history_a = runtime._sessions["A"]["conversation_history"]
        history_b = list(runtime._sessions["B"]["conversation_history"])
        response_a = runtime._sessions["A"]["current_response"]

        with unittest.mock.patch(
                "houdini_agent.core.runtime_state_mixin.QtCore.QTimer", _Timer):
            self._start_on_a_then_switch_to_b(runtime)
            runtime._on_agent_error("boom")

        self.assertEqual(history_a[-1], {
            "role": "assistant", "content": "[Error] boom",
        })
        self.assertEqual(runtime._sessions["B"]["conversation_history"], history_b)
        self.assertEqual(response_a.statuses, ["请求失败"])
        self.assertEqual(response_a.warning, "boom")
        self.assertIsNone(runtime._agent_session_id)
        self.assertEqual(runtime._session_id, "B")

    def test_agent_stop_after_switch_updates_origin_session_only(self):
        runtime = _Runtime()
        history_a = runtime._sessions["A"]["conversation_history"]
        history_b = list(runtime._sessions["B"]["conversation_history"])
        response_a = runtime._sessions["A"]["current_response"]

        with unittest.mock.patch(
                "houdini_agent.core.runtime_state_mixin.QtCore.QTimer", _Timer):
            self._start_on_a_then_switch_to_b(runtime)
            runtime._on_agent_stopped()

        self.assertEqual(history_a[-1], {
            "role": "assistant", "content": "[Stopped by user]",
        })
        self.assertEqual(runtime._sessions["B"]["conversation_history"], history_b)
        self.assertEqual(response_a.statuses, ["Stopped"])
        self.assertIsNone(runtime._agent_session_id)
        self.assertEqual(runtime._session_id, "B")


if __name__ == "__main__":
    unittest.main()
