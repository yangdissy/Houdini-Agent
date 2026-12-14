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
        with mock.patch('houdini_agent.core.runtime_state_mixin.QtCore.QTimer', _Timer):
            self._start_on_a_then_switch_to_b(runtime)
        runtime._context_summary = 'summary of B'
        runtime._cached_prompt_no_think = 'system'
        runtime._get_personality_injection = runtime._get_user_rules_injection = lambda: ''
        runtime._build_manual_mode_directive = lambda **kwargs: ''
        runtime._fix_message_alternation = lambda messages: messages
        runtime._auto_rag_retrieve = lambda *args, **kwargs: ''
        runtime._activate_long_term_memory = lambda message, scene_context: MemoryMixin._build_memory_query(runtime, message)
        runtime._get_context_reminder = lambda: ''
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
        runtime._agentError = mock.Mock()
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
        self.assertEqual(runtime._agentError.emit.call_args_list,
                         [mock.call('RuntimeError: stop before provider')] * 3)
        self.assertEqual(runtime.client.agent_loop_auto.call_count, 3)
        runtime._maintain_sleep_memory.assert_not_called()
        self.assertIsNone(runtime._pending_memory_reinforcement)
        counted = runtime.token_optimizer.calculate_message_tokens.call_args.args[0]
        self.assertEqual(counted[-1]['role'], 'user')
        self.assertIn('<retrieved_context>\ncontinue\nfrom A\n</retrieved_context>', counted[-1]['content'])
        self.assertEqual([call.kwargs['context_limit'] for call in finalize.call_args_list], [12000, 16000] * 3)
        messages = finalize.call_args.args[0].messages()
        contents = [message['content'] for message in messages]
        self.assertIn('from A', contents)
        self.assertIn('continue\nfrom A', contents)
        self.assertIn('summary of A', contents)
        self.assertNotIn('from B', str(contents))
        self.assertNotIn('summary of B', contents)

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