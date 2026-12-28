# -*- coding: utf-8 -*-
"""AIClient adaptive thinking hint tests."""

import unittest
import sys
import json
import tempfile
import threading
from pathlib import Path
from unittest import mock

if "requests" not in sys.modules:
    sys.modules["requests"] = mock.MagicMock(name="requests")

from houdini_agent.utils.ai_client import AIClient
from houdini_agent.utils.embedding import LocalEmbedder
from houdini_agent.core.tool_result_store import ToolResultStore


def _call(tool_name, args=None):
    return ("call_1", tool_name, args or {}, {})


class AIClientStartupTest(unittest.TestCase):
    def test_client_uses_session_without_loading_a_second_trust_store(self):
        with mock.patch.object(AIClient, '_read_api_key', return_value='offline'), \
                mock.patch('houdini_agent.utils.ai_client.WebSearcher'), \
                mock.patch('houdini_agent.utils.ai_client.requests.Session') as session, \
                mock.patch('ssl.create_default_context') as context:
            client = AIClient()
        context.assert_not_called()
        session.assert_called_once_with()
        self.assertIs(client._http_session, session.return_value)


class AIClientThinkingHintTest(unittest.TestCase):
    def test_compaction_uses_actual_anchor_and_stops_after_no_gain(self):
        for native in (True, False):
            with self.subTest(native=native):
                tool = self._tool_call_chunk('one') if native else {
                    'type': 'content', 'content': '```json\n{"tool":"inspect_node","args":{}}\n```'}
                client = self._loop_client([[tool, {'type': 'done'}],
                    [{'type': 'content', 'content': 'Complete.'}, {'type': 'done'}]])
                schemas = [{'type': 'function', 'function': {'name': 'inspect_node', 'description': 'inspect', 'parameters': {}}}]
                client._estimate_messages_tokens = mock.Mock(return_value=10)
                client._smart_compress_in_loop = mock.Mock(side_effect=lambda messages, *args, **kwargs: messages)
                limit = 16000
                threshold = client._compaction_threshold(limit)
                run = client.agent_loop_stream if native else client.agent_loop_json_mode
                result = run(messages=[{'role': 'user', 'content': 'inspect'}], tools_override=schemas,
                             provider='test-provider', model='test-model', context_limit=limit,
                             initial_actual_tokens=threshold, state_context='keep todo')
                self.assertTrue(result['ok'], result)
                client._smart_compress_in_loop.assert_called_once()
                args, kwargs = client._smart_compress_in_loop.call_args
                self.assertEqual(args[4], schemas if native else None)
                self.assertEqual(kwargs['state_context'], 'keep todo')
                self.assertEqual(kwargs['current_tokens'], threshold)

    def test_next_round_compaction_uses_provider_usage_and_counts_summary_once(self):
        for native in (True, False):
            with self.subTest(native=native):
                schema = {'name': 'inspect_node', 'description': 'inspect', 'parameters': {}}
                tool = self._tool_call_chunk('one') if native else {
                    'type': 'content', 'content': '```json\n{"tool":"inspect_node","args":{}}\n```'}
                usage = {'prompt_tokens': 13500, 'completion_tokens': 150, 'reasoning_tokens': 50, 'total_tokens': 13650}
                client = self._loop_client([[tool, {'type': 'done', 'usage': usage}],
                    [{'type': 'content', 'content': 'Complete.'}, {'type': 'done'}]])
                client._estimate_messages_tokens = mock.Mock(return_value=10)
                def compact(messages, *args, **kwargs):
                    self.assertEqual(kwargs['current_tokens'], 13600)
                    kwargs['meta_out'].update(usage={'prompt_tokens': 6, 'completion_tokens': 4}, model='test-model')
                    return messages[:1]
                client._smart_compress_in_loop = mock.Mock(side_effect=compact)
                notified = mock.Mock()
                run = client.agent_loop_stream if native else client.agent_loop_json_mode
                result = run(messages=[{'role': 'user', 'content': 'inspect'}], tools_override=[{'type': 'function', 'function': schema}],
                             provider='test-provider', model='test-model', context_limit=16000, on_compacted=notified)
                self.assertTrue(result['ok'], result)
                notified.assert_called_once()
                self.assertEqual(result['usage']['total_tokens'], 13660)
                self.assertEqual([rec['iteration'] for rec in result['call_records'] if rec['total_tokens'] == 10], [2])

    def test_of3d_default_effort_is_medium(self):
        client = AIClient.__new__(AIClient)
        for thinking in (False, True):
            payload = client._of3d_response_payload([], 'gpt-6.2-sol', None, None, 'auto', thinking, None)
            self.assertEqual(payload['reasoning']['effort'], 'medium')

    def test_of3d_effort_is_independent_of_thinking_summary(self):
        client = AIClient.__new__(AIClient)
        for level in ('default', 'low', 'medium', 'high'):
            client.of3d_reasoning_effort = level
            for thinking in (False, True):
                with self.subTest(level=level, thinking=thinking):
                    payload = client._of3d_response_payload(
                        [], 'gpt-6.2-sol', None, None, 'auto', thinking, None)
                    reasoning = payload.get('reasoning', {})
                    self.assertEqual(reasoning.get('effort'), None if level == 'default' else level)
                    self.assertEqual(reasoning.get('summary'), 'auto' if thinking else None)

    def test_of3d_responses_stream_preserves_tool_history(self):
        client = AIClient.__new__(AIClient)
        client._get_api_key = lambda provider: "test-key"
        client._fit_messages_to_request_body_budget = lambda messages, tools: (messages, 0)
        payloads = []

        class StreamResponse:
            status_code = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def iter_content(self, **kwargs):
                for event in (
                    {"type": "response.output_item.added", "output_index": 0,
                     "item": {"type": "function_call", "call_id": "call_next", "name": "test", "arguments": ""}},
                    {"type": "response.function_call_arguments.delta", "output_index": 0, "delta": "{}"},
                    {"type": "response.output_item.done", "output_index": 0,
                     "item": {"type": "function_call", "call_id": "call_next", "name": "test", "arguments": "{}"}},
                    {"type": "response.completed", "response": {"usage": {"input_tokens": 10, "output_tokens": 4}}},
                ):
                    yield ("data: " + json.dumps(event) + "\n\n").encode("utf-8")

        def capture_post(url, **kwargs):
            self.assertEqual(url, AIClient.OF3D_API_URL)
            payloads.append(kwargs["json"])
            return StreamResponse()

        client._http_session = mock.Mock(post=capture_post)
        client._max_retries = 1
        client._chunk_timeout = 10
        client._stop_event = threading.Event()
        events = list(client.chat_stream(
            messages=[{"role": "user", "content": "test"},
                      {"role": "assistant", "content": None, "tool_calls": [
                          {"id": "call_prev", "type": "function", "function": {"name": "test", "arguments": "{}"}}]},
                      {"role": "tool", "tool_call_id": "call_prev", "content": "result"}],
            model="gpt-6.1-sol", provider="of3d",
            tools=[{"type": "function", "function": {"name": "test", "parameters": {"type": "object"}}}],
        ))
        self.assertEqual(payloads[0]["model"], "gpt-6.1-sol")
        self.assertNotIn("messages", payloads[0])
        self.assertEqual(payloads[0]["input"][1]["call_id"], "call_prev")
        self.assertEqual(payloads[0]["input"][2], {
            "type": "function_call_output", "call_id": "call_prev", "output": "result"})
        self.assertEqual(payloads[0]["tools"][0]["name"], "test")
        self.assertEqual(events[-2]["tool_call"]["id"], "call_next")
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(events[-1]["finish_reason"], "tool_calls")
        self.assertEqual(events[-1]["usage"]["prompt_tokens"], 10)

    # Exercise the real HTTP readers and agent loops; only transport and dispatch are fake.
    _stream_providers = ('of3d', 'openai', 'duojie')

    def _wire_client(self, attempts):
        client = self._loop_client([])
        del client.chat_stream
        client._max_retries = 2
        client._retry_delay = 0
        client._chunk_timeout = 1
        client._get_api_key = lambda provider: 'offline'
        client._get_api_url = lambda provider, model: 'https://offline.invalid'
        client._is_anthropic_protocol = lambda provider, model: provider == 'duojie'
        client._fit_messages_to_request_body_budget = lambda messages, tools: (messages, 0)
        exceptions = mock.patch('houdini_agent.utils.ai_client.requests.exceptions',
                                Timeout=TimeoutError, ConnectionError=ConnectionError,
                                ChunkedEncodingError=EOFError)
        exceptions.start()
        self.addCleanup(exceptions.stop)

        def read(events):
            for event in events:
                if isinstance(event, Exception):
                    raise event
                data = event if isinstance(event, str) else json.dumps(event)
                yield ('data: ' + data + '\n\n').encode()

        responses = []
        for events in attempts:
            r = mock.MagicMock(status_code=200)
            r.__enter__.return_value = r
            r.iter_content.return_value = read(events)
            responses.append(r)
        client._http_session = mock.Mock()
        client._http_session.post.side_effect = responses
        return client

    @staticmethod
    def _wire_attempt(provider, ids=(), text='preview', arguments='{}'):
        # body ends after the last *local* completion, before the response terminal.
        if provider == 'of3d':
            body = [{'type': 'response.output_text.delta', 'delta': text}]
            for i, call_id in enumerate(ids):
                item = {'type': 'function_call', 'call_id': call_id, 'name': 'inspect_node'}
                body.extend([
                    {'type': 'response.output_item.added', 'output_index': i, 'item': item},
                    {'type': 'response.function_call_arguments.delta', 'output_index': i, 'delta': arguments},
                    {'type': 'response.output_item.done', 'output_index': i, 'item': dict(item, arguments=arguments)},
                ])
            return body, [{'type': 'response.completed', 'response': {'usage': {'output_tokens': 4}}}]
        if provider == 'openai':
            body = [{'choices': [{'delta': {'content': text}}]}]
            for i, call_id in enumerate(ids):
                body.append({'choices': [{'delta': {'tool_calls': [{'index': i, 'id': call_id,
                    'function': {'name': 'inspect_node', 'arguments': arguments}}]}}]})
            body.append({'choices': [{'delta': {}, 'finish_reason': 'tool_calls' if ids else 'stop'}]})
            return body, [{'choices': [], 'usage': {'completion_tokens': 4}}, '[DONE]']
        body = [{'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': text}}]
        for i, call_id in enumerate(ids, 1):
            body.extend([
                {'type': 'content_block_start', 'index': i, 'content_block': {
                    'type': 'tool_use', 'name': 'inspect_node', 'id': call_id, 'input': {}}},
                {'type': 'content_block_delta', 'index': i, 'delta': {'type': 'input_json_delta', 'partial_json': arguments}},
                {'type': 'content_block_stop', 'index': i},
            ])
        body.append({'type': 'message_delta', 'delta': {'stop_reason': 'tool_use' if ids else 'end_turn'},
                     'usage': {'output_tokens': 4}})
        return body, [{'type': 'message_stop'}]

    def test_provider_faults_stay_private_through_agent_history_and_restart(self):
        import contextlib
        import io
        import tempfile
        from pathlib import Path
        from tests.test_harness_execution_boundary import HarnessExecutionBoundaryTest
        from houdini_agent.core.cache_mixin import _restore_interruption
        from houdini_agent.core.run_recovery import RunProgress
        from houdini_agent.core.session_state import SessionState
        from houdini_agent.core.workspace_persistence import save_workspace, load_restore_plan

        marker = "private-synthetic-value"
        echo = f"https://example.invalid/?token={marker} body={marker}"
        error = {"message": echo}
        cases = [
            ("openai", "http_json", []), ("openai", "http_text", []),
            ("openai", "event", [{"error": error}]),
            ("of3d", "connection", [ConnectionError(echo)]),
            ("of3d", "event", [{"type": "response.failed", "response": {
                "error": error, "usage": {"input_tokens": 9, "output_tokens": 2}}}]),
            ("openai", "connection", [ConnectionError(echo)]),
            ("openai", "exception", [RuntimeError(echo)]),
        ]
        for provider, source, frames in cases:
            for written in (False, True):
                with self.subTest(provider=provider, source=source, written=written):
                    fixture = HarnessExecutionBoundaryTest()
                    self.addCleanup(fixture.doCleanups)
                    text = "Create a box"
                    tab, request, _ = fixture._idle_input(text, False)
                    tab._on_send()
                    sid = tab._agent_session_id = tab._session_id
                    tab._run_progress = RunProgress(False)
                    tab._add_tool_result = mock.Mock()
                    tab._append_session_diagnostics_records = mock.Mock()
                    retries = not written and (source.startswith("http") or source == "connection")
                    attempts = 4 if retries else 1
                    client = self._wire_client([frames] * attempts)
                    client._max_retries = 1
                    client._of3d_observer = mock.Mock()
                    if source.startswith("http"):
                        responses = list(client._http_session.post.side_effect)
                        for response in responses:
                            response.status_code = 401
                            response.json.return_value = {"error": error} if source == "http_json" else {}
                            response.text = echo
                        client._http_session.post.side_effect = responses
                    client._tool_executor = tab._execute_tool_with_todo
                    del client._get_streaming_tool_executor
                    stream = client.chat_stream
                    if written:
                        call = self._tool_call_chunk("call_box", "create_node")
                        call["tool_call"]["function"]["arguments"] = json.dumps(
                            dict(parent_path="/obj/gui_fixture", node_type="box"))
                        client.chat_stream = mock.Mock(side_effect=[iter([call, dict(type="done")]),
                            stream([], provider=provider, model="test")])
                    result = {}

                    def run(_, payload, *, tool_exposure, events, **kw):
                        result.update(client.agent_loop_stream(messages=payload.messages, tools_override=payload.tools,
                            model="test", provider=provider, tool_exposure=tool_exposure, max_iterations=6,
                            on_tool_call=events.tool_call, on_tool_result=events.tool_result,
                            on_iteration_start=events.iteration))
                        return result

                    with contextlib.redirect_stdout(io.StringIO()) as output:
                        request(text, existing=True, runner=run)
                        tab._finish_run_output = mock.Mock(return_value=True)
                        tab._agent_response = tab._current_response = None
                        tab._set_running = lambda _: setattr(tab, "_agent_session_id", None)
                        tab._on_agent_finished()
                    self.assertFalse(result["ok"])
                    self.assertEqual(tab._execute_tool_in_main_thread.call_count, int(written))
                    self.assertEqual(result["write_status"], "executed" if written else "not_started")
                    history = tab._conversation_history
                    state = SessionState(sid, "now", history, interruption=tab._sessions[sid]["recovery"].checkpoint())
                    with tempfile.TemporaryDirectory() as tmp:
                        self.assertTrue(save_workspace(Path(tmp), {sid: state}, [(sid, "A")], sid))
                        record = load_restore_plan(Path(tmp)).sessions[0][2]
                        for path in Path(tmp).rglob("*"):
                            if path.is_file():
                                self.assertNotIn(marker.encode(), path.read_bytes())
                    self.assertEqual(history, record.conversation_history)
                    restored = {}
                    _restore_interruption(restored, record.interruption)
                    self.assertEqual(bool(restored.get("writes_paused")), written)
                    self.assertEqual([m["tool_call_id"] for m in history if m["role"] == "tool"],
                                     ["call_box"] if written else [])
                    self.assertEqual(client._http_session.post.call_count, attempts)
                    if source.startswith("http"):
                        self.assertIn("HTTP 401", history[-1]["content"])
                    if written:
                        self.assertIn("核验未完成", history[-1]["content"])
                        self.assertEqual(history[-3]["tool_calls"][0]["id"], "call_box")
                        tab._sessions[sid] = restored
                        tab._retry_last_request()
                        self.assertFalse(tab._start_agent_run.call_args.args[0]["use_agent"])
                        tab._execute_tool_in_main_thread.assert_called_once()
                    telemetry = client._of3d_observer.submit.call_args_list
                    if provider == "of3d":
                        self.assertEqual(len(telemetry), attempts)
                        last = telemetry[-1].args[0]
                        self.assertEqual(last["status"], "connection_error" if source == "connection" else "failed")
                        if source == "event":
                            self.assertEqual(last["usage"]["completion_tokens"], 2)
                    for captured in (result, output.getvalue(), history, telemetry,
                                     tab._append_session_diagnostics_records.call_args_list):
                        self.assertNotIn(marker, str(captured))

    def test_provider_error_keeps_retry_classification_without_remote_detail(self):
        from houdini_agent.utils.provider_adapters import AnthropicStreamEventParser

        client = self._wire_client([[], []])
        first, second = client._http_session.post.side_effect
        first.status_code = 400
        first.json.return_value = {"error": {"message": "temperature only 1 private-detail"}}
        second.iter_content.return_value = [b'data: [DONE]\n\n']
        client._http_session.post.side_effect = [first, second]
        events = list(client.chat_stream([], provider="openai", model="test"))
        self.assertEqual(client._http_session.post.call_count, 2)
        self.assertEqual(client._http_session.post.call_args.kwargs["json"]["temperature"], 1)
        self.assertNotIn("private-detail", str(events))
        for message, flag in (("too many tokens", "context"), ("HTTP 503", "transient"),
                              ("tool_call_id", "unpaired"), ("Connection broken", "native_transient"),
                              ("function tools with reasoning_effort", "reasoning")):
            first.json.return_value = {"error": {"message": message + " private-detail"}}
            chunk = client._stream_http_error(first, 0)
            self.assertIn(flag, chunk["error_flags"])
            self.assertNotIn("private-detail", str(chunk))
        parser = AnthropicStreamEventParser(client._parse_usage, False)
        self.assertNotIn("private-detail", str(parser.process_event("error", json.dumps(first.json()))))

    def test_nonstream_provider_errors_omit_body_and_url(self):
        for provider in ("of3d", "openai", "duojie"):
            client = self._wire_client([[]])
            client._max_retries = 1
            response = next(client._http_session.post.side_effect)
            client._http_session.post.side_effect = [response]
            response.status_code = 200 if provider == "of3d" else 403
            response.json.return_value = {"status": "failed", "error": {"message": "private-detail"}}
            response.raise_for_status.side_effect = RuntimeError("https://example.invalid/?token=private-detail")
            result = client.chat([], provider=provider, model="test")
            self.assertFalse(result["ok"])
            self.assertNotIn("private-detail", str(result))
            if provider != "of3d":
                self.assertIn("403", result["error"])

    def test_stream_fault_never_forwards_untrusted_exception_payloads(self):
        for args in ((), ("",), ("connection refused\nAuthorization: Bearer synthetic-token",),
                     ("password=synthetic",), ("https://user:synthetic@example.invalid",),
                     ('{"messages":[{"content":"private example"}]}',), ("private example",),
                     ({"body": "private example"},), ("transport fault", "private example")):
            exc = RuntimeError(*args)
            client = self._wire_client([[exc]])
            events = list(client.chat_stream([], provider="openai", model="test"))
            self.assertEqual(events[-1]["error"], "请求失败: (RuntimeError)")
            client.chat_stream = mock.Mock(side_effect=exc)
            self.assertEqual(list(client._agent_chunks())[0]["error"], "Stream interrupted (RuntimeError)")

    def test_transport_commits_only_successful_attempt_including_identical_calls(self):
        for provider in self._stream_providers:
            first, _ = self._wire_attempt(provider, ['stale'])
            second, terminal = self._wire_attempt(provider, ['one', 'two'])
            for end, expected in ((terminal, ['one', 'two']), ([TimeoutError()], [])):
                with self.subTest(provider=provider, expected=expected):
                    client = self._wire_client([first + [ConnectionError('offline')], second + end])
                    stream = client.chat_stream([], provider=provider, model='test')
                    self.assertEqual(next(stream), {'type': 'content', 'content': 'preview'})
                    self.assertEqual(next(stream)['type'], 'tool_args_delta')
                    events = list(stream)
                    self.assertEqual(client._http_session.post.call_count, 2)
                    self.assertEqual([e['tool_call']['id'] for e in events if e['type'] == 'tool_call'], expected)
                    self.assertEqual(events[-1]['type'], 'done' if expected else 'error')
                    if expected:
                        self.assertEqual([e['type'] for e in events[-3:]], ['tool_call', 'tool_call', 'done'])
                        self.assertEqual(events[-1]['usage']['completion_tokens'], 4)

    def test_incomplete_eof_or_invalid_final_argument_never_publishes_a_prefix(self):
        for provider in self._stream_providers:
            body, _ = self._wire_attempt(provider, ['one'])
            if provider == 'openai':
                body.pop()  # clean EOF without finish_reason (even a complete JSON object is not enough)
            bad, end = self._wire_attempt(provider, ['zero', 'bad'], arguments='{}')
            if provider == 'of3d':
                bad[-1]['item']['arguments'] = '{}{'
            elif provider == 'openai':
                bad[-2]['choices'][0]['delta']['tool_calls'][0]['function']['arguments'] = '{}{'
            else:
                bad[-3]['delta']['partial_json'] = '{}{'
            for attempts in ([body, body], [bad + end]):
                with self.subTest(provider=provider, attempts=len(attempts)):
                    client = self._wire_client(attempts)
                    events = list(client.chat_stream([], provider=provider, model='test'))
                    self.assertFalse(any(e['type'] in ('tool_call', 'done') for e in events))
                    self.assertEqual(events[-1]['type'], 'error')
                    self.assertEqual(client._http_session.post.call_count, len(attempts))

    def test_wire_retry_to_dispatch_native_and_text_json(self):
        schemas = [{'type': 'function', 'function': {'name': 'inspect_node', 'description': 'inspect', 'parameters': {}}}]
        cmd = '```json\n{"tool":"inspect_node","args":{}}\n```'
        for provider in self._stream_providers:
            for native in (True, False):
                with self.subTest(provider=provider, native=native):
                    args = {'ids': ['one']} if native else {'text': cmd}
                    body, end = self._wire_attempt(provider, **args)
                    answer, stop = self._wire_attempt(provider, text='Complete.')
                    client = self._wire_client([body + [EOFError('disconnect')], body + end, answer + stop])
                    run = client.agent_loop_stream if native else client.agent_loop_json_mode
                    resets = mock.Mock()
                    result = run(messages=[{'role': 'user', 'content': 'inspect'}], tools_override=schemas,
                                 provider=provider, model='test-model', on_attempt_reset=resets)
                    resets.assert_called_once_with()
                    self.assertTrue(result['ok'], result)
                    dispatch = client._get_streaming_tool_executor.return_value.execute_round
                    dispatch.assert_called_once()
                    self.assertEqual(len(dispatch.call_args.args[0]), 1)
                    self.assertEqual([c['tool_name'] for c in result['tool_calls_history']], ['inspect_node'])

    def test_protocol_completion_boundaries(self):
        for provider in self._stream_providers:
            body, end = self._wire_attempt(provider, ['one'])
            if provider == 'of3d':
                cases = [(body[:-1] + end, False)]  # completed with an open function item
            elif provider == 'duojie':
                cases = [(body[:-2] + body[-1:] + end, False)]  # message_stop with an open tool block
            else:
                cases = [(body + end[:-1], True),  # clean EOF after finish and usage
                         (body[:-1] + end, False),  # [DONE] without choice finish
                         (body[:-1] + [{'choices': [{'delta': {}, 'finish_reason': 'length'}]}] + end, False)]
            for events, success in cases:
                with self.subTest(provider=provider, success=success):
                    result = list(self._wire_client([events]).chat_stream([], provider=provider, model='test'))
                    self.assertEqual([e['type'] for e in result if e['type'] in ('tool_call', 'done', 'error')],
                                     ['tool_call', 'done'] if success else ['error'])
                    if success:
                        self.assertEqual(result[-1]['usage']['completion_tokens'], 4)

    def test_untrusted_finish_reason_is_not_a_diagnostic(self):
        for native in (True, False):
            for reason in ("length", "private example"):
                body, end = self._wire_attempt("openai", ["stale"] if native else [],
                    text="" if native else '```json\n{"tool":"inspect_node","args":{}}\n```')
                body[-1]["choices"][0]["finish_reason"] = reason
                client = self._wire_client([body + end])
                run = client.agent_loop_stream if native else client.agent_loop_json_mode
                result = run(messages=[dict(role="user", content="inspect")], tools_override=[],
                             provider="openai", model="test", max_iterations=1)
                self.assertFalse(result["ok"])
                self.assertIn("length" if reason == "length" else "unknown", result["error"])
                self.assertNotIn("private example", str(result))
                client._get_streaming_tool_executor.return_value.execute_round.assert_not_called()

    def test_json_dispatch_rejects_incomplete_or_failed_round(self):
        cmd = {'type': 'content', 'content': '```json\n{"tool":"inspect_node","args":{}}\n```'}
        for end in ([], [{'type': 'stopped'}], [{'type': 'done', 'finish_reason': 'length'}],
                    [{'type': 'error', 'error': 'HTTP 503'}]):
            with self.subTest(end=end):
                client = self._loop_client([[cmd] + end, [{'type': 'content', 'content': 'Complete.'}, {'type': 'done'}]])
                with mock.patch('houdini_agent.utils.ai_client.time.sleep'):
                    result = client.agent_loop_json_mode(messages=[{'role': 'user', 'content': 'inspect'}],
                        tools_override=[{'type': 'function', 'function': {
                            'name': 'inspect_node', 'description': 'inspect', 'parameters': {}}}])
                self.assertEqual(result['ok'], bool(end and end[0]['type'] == 'error'))  # 503 recovered on next round
                client._get_streaming_tool_executor.return_value.execute_round.assert_not_called()

    def test_of3d_stream_reports_gateway_error_event_without_type(self):
        client = AIClient.__new__(AIClient)
        client._get_api_key = lambda provider: "test-key"
        client._fit_messages_to_request_body_budget = lambda messages, tools: (messages, 0)
        client._max_retries = 1
        client._chunk_timeout = 10
        client._stop_event = threading.Event()

        class StreamResponse:
            status_code = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def iter_content(self, **kwargs):
                yield b'event: error\ndata: {"error": {"message": "model_endpoint_mismatch"}}\n\n'

        client._http_session = mock.Mock(post=lambda *args, **kwargs: StreamResponse())
        events = list(client.chat_stream([{"role": "user", "content": "test"}],
                                         model="gpt-6-sol", provider="of3d"))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["type"], "error")
        self.assertIn("model_endpoint_mismatch", events[0]["error"])
        self.assertNotIn("native_tools_unsupported", events[0])

    def test_stream_marks_only_explicit_native_tools_http_rejections(self):
        cases = (
            (400, {"message": "This model does not support tools"}, True),
            (422, "Tools are not supported by this model.", True),
            (400, {"message": "Unsupported parameter: 'tools'."}, True),
            (400, {"message": "This model does not support tools with reasoning_effort"}, False),
            (400, {"message": "Invalid schema for tools[0]"}, False),
            (400, {"message": "Unpaired tool_calls in history"}, False),
            (401, {"message": "Missing API key"}, False),
            (403, {"message": "This model does not support tools"}, False),
            (413, {"message": "Payload too large"}, False),
            (429, {"message": "Rate limit exceeded"}, False),
        )
        client = AIClient.__new__(AIClient)
        client._get_api_key = lambda provider: "test-key"
        client._get_api_url = lambda provider, model: "http://localhost"
        client._is_anthropic_protocol = lambda provider, model: provider == "duojie"
        client._fit_messages_to_request_body_budget = lambda messages, tools: (messages, 0)
        client._max_retries = 1
        client._chunk_timeout = 10
        tools = [{"type": "function", "function": {"name": "inspect_node", "parameters": {"type": "object"}}}]
        for provider in ("openai", "of3d", "duojie"):
            for status, error, expected in cases:
                with self.subTest(provider=provider, status=status, error=error):
                    response = mock.MagicMock(status_code=status, text=json.dumps({"error": error}))
                    response.__enter__.return_value = response
                    response.json.return_value = {"error": error}
                    client._http_session = mock.Mock()
                    client._http_session.post.return_value = response

                    events = list(client.chat_stream([{"role": "user", "content": "inspect"}],
                                                     model="test-model", provider=provider, tools=tools))

                    self.assertEqual(len(events), 1)
                    self.assertEqual(events[0]["type"], "error")
                    self.assertTrue(events[0]["error"].startswith(f"HTTP {status}:"))
                    self.assertEqual(events[0].get("native_tools_unsupported", False), expected)

    def test_of3d_responses_preserves_reasoning_and_rejects_incomplete(self):
        client = AIClient.__new__(AIClient)
        client._get_api_key = lambda provider: "test-key"
        client._fit_messages_to_request_body_budget = lambda messages, tools: (messages, 0)
        client._max_retries = 1
        client._chunk_timeout = 10
        client._stop_event = threading.Event()
        reasoning = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "encrypted"}

        class StreamResponse:
            status_code = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def iter_content(self, **kwargs):
                for event in (
                    {"type": "response.output_item.done", "output_index": 0, "item": reasoning},
                    {"type": "response.incomplete", "response": {
                        "incomplete_details": {"reason": "max_output_tokens"}}},
                ):
                    yield ("event: " + event["type"] + "\n" +
                           "data: " + json.dumps(event) + "\n\n").encode("utf-8")

        client._http_session = mock.Mock(post=lambda *args, **kwargs: StreamResponse())
        events = list(client.chat_stream([{"role": "user", "content": "test"}],
                                         model="gpt-6-sol", provider="of3d"))
        self.assertEqual(events[0], {"type": "response_item", "item": reasoning})
        self.assertEqual(events[-1]["type"], "error")
        self.assertIn("max_output_tokens", events[-1]["error"])
        self.assertEqual(client._of3d_response_input([{
            "role": "assistant", "content": None, "response_items": [reasoning],
            "tool_calls": [{"id": "call_1", "function": {"name": "test", "arguments": "{}"}}]
        }])[0], reasoning)

    def test_of3d_nonstream_uses_responses_and_returns_chat_shape(self):
        client = AIClient.__new__(AIClient)
        client._get_api_key = lambda provider: "test-key"
        client._max_retries = 1
        response = mock.Mock(status_code=200)
        response.json.return_value = {
            "status": "completed", "output": [
                {"type": "message", "content": [{"type": "output_text", "text": "ok"}]},
                {"type": "function_call", "call_id": "call_1", "name": "test", "arguments": "{}"}],
            "usage": {"input_tokens": 7, "output_tokens": 2}}
        client._http_session = mock.Mock(post=mock.Mock(return_value=response))
        result = client.chat([{"role": "user", "content": "test"}],
                             model="gpt-6-sol", provider="of3d")
        payload = client._http_session.post.call_args.kwargs["json"]
        self.assertEqual(client._http_session.post.call_args.args[0], AIClient.OF3D_API_URL)
        self.assertNotIn("messages", payload)
        self.assertEqual(payload["input"], [{"role": "user", "content": "test"}])
        self.assertEqual(result["content"], "ok")
        self.assertEqual(result["tool_calls"][0]["id"], "call_1")
        self.assertEqual(result["usage"]["prompt_tokens"], 7)

    def test_stream_retries_false_missing_write_tool_claim(self):
        tool = {
            "type": "function",
            "function": {"name": "set_node_parameter", "description": "set", "parameters": {}},
        }
        client = self._loop_client([
            [
                {"type": "content", "content": "当前缺少可执行的参数修改工具，我暂时无法直接修改场景。"},
                {"type": "done", "usage": {}},
            ],
            [
                {"type": "content", "content": "已继续执行。"},
                {"type": "done", "usage": {}},
            ],
        ])

        result = client.agent_loop_stream(
            messages=[{"role": "user", "content": "关闭 File Range"}],
            tools_override=[tool],
            model="test-model",
            provider="test-provider",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(client.chat_stream.call_count, 2)
        retry_messages = client.chat_stream.call_args_list[1].kwargs["messages"]
        self.assertIn("set_node_parameter", retry_messages[-1]["content"])

    def test_missing_write_tool_claim_is_not_retried_without_write_tools(self):
        client = self._loop_client([
            [
                {"type": "content", "content": "当前无法直接修改场景。"},
                {"type": "done", "usage": {}},
            ],
        ])

        result = client.agent_loop_stream(
            messages=[{"role": "user", "content": "修改场景"}],
            tools_override=[],
            model="test-model",
            provider="test-provider",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(client.chat_stream.call_count, 1)

    def test_comment_only_request_keeps_verification_scope_across_tool_protocols(self):
        from houdini_agent.core.prompt_manager import build_system_prompt_sections

        core = ''.join(section.content for section in build_system_prompt_sections(False, False, 'en'))
        for mode in ('agent_loop_stream', 'agent_loop_json_mode'):
            with self.subTest(mode=mode):
                client = self._loop_client([
                    [{"type": "content", "content": "Done."}, {"type": "done", "usage": {}}],
                ])
                result = getattr(client, mode)(
                    messages=[{"role": "system", "content": core},
                              {"role": "user", "content": "Only update the node comment."}],
                    tools_override=[], model="test-model", provider="test-provider",
                )
                self.assertTrue(result['ok'])
                sent = client.chat_stream.call_args_list[0].kwargs['messages']
                instructions = '\n'.join(msg['content'] for msg in sent if msg['role'] == 'system')
                self.assertIn('do not cook geometry merely to validate these edits', instructions)
                self.assertNotIn('几何点数非零', instructions)
                self.assertNotIn('function calling only', instructions)
                if mode == 'agent_loop_json_mode':
                    self.assertIn('```json', instructions)

    def test_json_mode_retries_false_missing_write_tool_claim(self):
        tool = {
            "type": "function",
            "function": {"name": "set_node_parameter", "description": "set", "parameters": {}},
        }
        responses = iter([
            "当前缺少可执行的参数修改工具，我暂时无法直接修改场景。",
            "已继续执行。",
        ])
        client = self._loop_client([])
        client.chat_stream = mock.Mock(side_effect=lambda **kwargs: iter([
            {"type": "content", "content": next(responses)},
            {"type": "done", "usage": {}},
        ]))

        result = client.agent_loop_json_mode(
            messages=[{"role": "user", "content": "关闭 File Range"}],
            tools_override=[tool],
            model="test-model",
            provider="test-provider",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(client.chat_stream.call_count, 2)
        retry_messages = client.chat_stream.call_args_list[1].kwargs["messages"]
        self.assertIn("set_node_parameter", retry_messages[-1]["content"])

    def test_json_mode_passes_model_order_to_streaming_executor(self):
        tools = [
            {"type": "function", "function": {"name": name, "description": name, "parameters": {}}}
            for name in ("create_node", "inspect_node")
        ]
        calls = (
            '```json\n{"tool":"create_node","args":{"node_type":"geo"}}\n```\n'
            '```json\n{"tool":"inspect_node","args":{"node_path":"/obj/geo1"}}\n```'
        )
        client = self._loop_client([
            [{"type": "content", "content": calls}, {"type": "done", "usage": {}}],
            [{"type": "content", "content": "Complete."}, {"type": "done", "usage": {}}],
        ])
        client._get_streaming_tool_executor.return_value.execute_round.return_value = {
            "results_ordered": [
                {"success": True, "result": "created"},
                {"success": True, "result": "inspected"},
            ],
            "dedup_flags": [False, False],
            "early_skip_count": 0,
        }

        result = client.agent_loop_json_mode(
            messages=[{"role": "user", "content": "create then inspect"}],
            tools_override=tools,
            model="test-model",
            provider="test-provider",
        )

        self.assertTrue(result["ok"])
        executor_calls = client._get_streaming_tool_executor.return_value.execute_round.call_args.args[0]
        self.assertEqual([call[1] for call in executor_calls], ["create_node", "inspect_node"])

    def test_json_discovery_refreshes_one_tool_prompt_and_rejects_early_call(self):
        import copy
        from houdini_agent.core.agent_request_assembly import ToolExposureState
        from houdini_agent.core.streaming_tool_executor import StreamingToolExecutor
        from houdini_agent.utils.tool_registry import ToolRegistry

        registry = ToolRegistry()
        schemas = [{"type": "function", "function": {"name": name, "description": name, "parameters": {}}}
                   for name in ("search_tool_contracts", "get_usd_prim_info")]
        registry.register_core_tools(schemas)
        exposure = ToolExposureState(registry, schemas[:1])
        search = '```json\n{"tool":"search_tool_contracts","args":{"query":"get_usd_prim_info","load":true}}\n```'
        inspect = '```json\n{"tool":"get_usd_prim_info","args":{}}\n```'
        responses = iter([search + '\n' + inspect, inspect, "Complete."])
        requests = []
        calls = []
        client = self._loop_client([])
        client._batch_tool_executor = None
        client._tool_executor = lambda name, **args: (
            exposure.load(args["query"]) if name == "search_tool_contracts"
            else calls.append(name) or {"success": True, "result": "inspected"}
        )
        client._get_streaming_tool_executor.return_value = StreamingToolExecutor(
            lambda name, args: client._tool_executor(name, **args), lambda args: {}, lambda args: {},
        )

        def stream(**kwargs):
            requests.append(copy.deepcopy(kwargs["messages"]))
            return iter([{"type": "content", "content": next(responses)}, {"type": "done", "usage": {}}])

        client.chat_stream = stream
        result = client.agent_loop_json_mode(
            messages=[{"role": "user", "content": "inspect USD"}], tools_override=schemas[:1],
            tool_exposure=exposure, model="test-model", provider="test-provider",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(calls, ["get_usd_prim_info"])
        inspect_results = [entry["result"] for entry in result["tool_calls_history"]
                   if entry["tool_name"] == "get_usd_prim_info"]
        self.assertEqual(len(inspect_results), 2)
        self.assertEqual(inspect_results[0]["error_code"], "tool_not_exposed")
        self.assertTrue(inspect_results[1]["success"])
        first_prompts = [message["content"] for message in requests[0] if message["role"] == "system"]
        second_prompts = [message["content"] for message in requests[1] if message["role"] == "system"]
        self.assertNotIn("**get_usd_prim_info**", '\n'.join(first_prompts))
        self.assertIn("**get_usd_prim_info**", '\n'.join(second_prompts))
        self.assertEqual(sum(prompt.count("## 可用工具") for prompt in second_prompts), 1)

    def test_json_discovery_does_not_finish_before_using_loaded_tool(self):
        from houdini_agent.core.agent_request_assembly import ToolExposureState
        from houdini_agent.core.streaming_tool_executor import StreamingToolExecutor
        from houdini_agent.utils.tool_registry import ToolRegistry

        registry = ToolRegistry()
        schemas = [{"type": "function", "function": {"name": name, "description": name, "parameters": {}}}
                   for name in ("search_tool_contracts", "get_usd_prim_info")]
        registry.register_core_tools(schemas)
        exposure = ToolExposureState(registry, schemas[:1])
        responses = iter([
            '```json\n{"tool":"search_tool_contracts","args":{"query":"get_usd_prim_info","load":true}}\n```',
            "请回复继续，我再读取目标。",
            '```json\n{"tool":"get_usd_prim_info","args":{}}\n```',
            "Complete.",
        ])
        calls = []
        client = self._loop_client([])
        client._tool_executor = lambda name, **args: (
            exposure.load(args["query"]) if name == "search_tool_contracts"
            else calls.append(name) or {"success": True, "result": "inspected"}
        )
        client._get_streaming_tool_executor.return_value = StreamingToolExecutor(
            lambda name, args: client._tool_executor(name, **args), lambda args: {}, lambda args: {},
        )
        client.chat_stream = lambda **kwargs: iter([
            {"type": "content", "content": next(responses)}, {"type": "done", "usage": {}},
        ])

        result = client.agent_loop_json_mode(
            messages=[{"role": "user", "content": "inspect USD"}], tools_override=schemas[:1],
            tool_exposure=exposure, model="test-model", provider="test-provider",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(calls, ["get_usd_prim_info"])
        self.assertIn("Complete.", result["content"])

    def test_native_discovery_does_not_finish_before_using_loaded_tool(self):
        from houdini_agent.core.agent_request_assembly import ToolExposureState
        from houdini_agent.core.streaming_tool_executor import StreamingToolExecutor
        from houdini_agent.utils.tool_registry import ToolRegistry

        registry = ToolRegistry()
        schemas = [{"type": "function", "function": {"name": name, "description": name, "parameters": {}}}
                   for name in ("search_tool_contracts", "execute_python")]
        registry.register_core_tools(schemas)
        exposure = ToolExposureState(registry, schemas[:1])
        search = {"type": "tool_call", "tool_call": {
            "id": "search-1", "type": "function", "function": {
                "name": "search_tool_contracts", "arguments": '{"query":"execute_python","load":true}',
            },
        }}
        execute = self._tool_call_chunk("execute-1", "execute_python")
        client = self._loop_client([
            [search, {"type": "done", "usage": {}}],
            [{"type": "content", "content": "The tool is loaded; continue next turn."}, {"type": "done", "usage": {}}],
            [execute, {"type": "done", "usage": {}}],
            [{"type": "content", "content": "Complete."}, {"type": "done", "usage": {}}],
        ])
        calls = []
        client._tool_executor = lambda name, **args: (
            exposure.load(args["query"]) if name == "search_tool_contracts"
            else calls.append(name) or {"success": True, "result": "executed"}
        )
        client._get_streaming_tool_executor.return_value = StreamingToolExecutor(
            lambda name, args: client._tool_executor(name, **args), lambda args: {}, lambda args: {},
        )

        result = client.agent_loop_stream(
            messages=[{"role": "user", "content": "load Python and fix the node"}],
            tool_exposure=exposure, tools_override=schemas[:1],
            model="test-model", provider="test-provider",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(calls, ["execute_python"])
        self.assertEqual(result["final_content"].strip(), "Complete.")

    def test_prepared_request_executes_readonly_tool_without_ui(self):
        from houdini_agent.core.agent_execution import ExecutionEvents, execute_agent_request
        from houdini_agent.core.agent_request_assembly import AgentRequest, ToolExposureState
        from houdini_agent.core.streaming_tool_executor import StreamingToolExecutor
        from houdini_agent.utils.tool_registry import ToolRegistry

        schemas = [{'type': 'function', 'function': {'name': 'inspect_node', 'parameters': {}}}]
        registry = ToolRegistry()
        registry.register_core_tools(schemas)
        for native in (True, False):
            with self.subTest(native=native):
                call = self._tool_call_chunk('inspect-1') if native else {
                    'type': 'content', 'content': '```json\n{"tool":"inspect_node","args":{}}\n```'}
                done = {'type': 'done', 'usage': {}}
                client = self._loop_client([[call, done], [{'type': 'content', 'content': 'Complete.'}, done]])
                client._supports_function_calling = mock.Mock(return_value=native)
                handler = mock.Mock(return_value={'success': True, 'result': 'inspected'})
                client._get_streaming_tool_executor.return_value = StreamingToolExecutor(handler, None, None)
                sink = mock.Mock()
                result = execute_agent_request(client,
                    AgentRequest([{'role': 'user', 'content': 'inspect'}], schemas, mock.Mock()),
                    mode='ask', model='test-model', provider='test-provider', enable_thinking=False,
                    supports_vision=False, context_limit=16000, tool_exposure=ToolExposureState(registry, schemas),
                    run_limits={}, plan_resume=None, initial_actual_tokens=0, state_context='',
                    events=ExecutionEvents(sink.generating, sink.content, sink.thinking, sink.tool_call,
                                           sink.tool_result, sink.delta, sink.iteration, sink.compacted))
                self.assertTrue(result['ok'])
                if native:
                    self.assertEqual(result['final_content'].strip(), 'Complete.')
                else:
                    self.assertTrue(result['content'].rstrip().endswith('Complete.'))
                handler.assert_called_once_with('inspect_node', {})
                self.assertEqual(sink.tool_result.call_args.args[2]['result'], 'inspected')

    def test_mixed_round_pairs_and_audits_native_and_json(self):
        from houdini_agent.core.agent_request_assembly import ToolExposureState
        from houdini_agent.core.streaming_tool_executor import StreamingToolExecutor
        from houdini_agent.utils.tool_registry import ToolRegistry

        names = ('inspect_node', 'list_skills', 'unexposed_tool')
        schemas = [{'type': 'function', 'function': {'name': name, 'description': name, 'parameters': {}}}
                   for name in names]
        for native in (True, False):
            with self.subTest(native=native):
                registry = ToolRegistry()
                registry.register_core_tools(schemas)
                events = []
                exposure = ToolExposureState(registry, schemas[:2], record_event=events.append)
                handler = mock.Mock(side_effect=lambda name, args: {
                    'success': True, 'result': 'value-' + name, 'audit_call_id': 'audit-' + name,
                })
                streams = []
                for round_names in ([names[0]], [names[1], names[2], names[0]]):
                    if native:
                        chunks = [self._tool_call_chunk('id-' + str(index), name)
                                  for index, name in enumerate(round_names)]
                    else:
                        chunks = [{'type': 'content', 'content': '\n'.join(
                            '```json\n{"tool":"%s","args":{}}\n```' % name for name in round_names)}]
                    streams.append(chunks + [{'type': 'done', 'usage': {}}])
                streams.append([{'type': 'content', 'content': 'Complete.'}, {'type': 'done', 'usage': {}}])
                client = self._loop_client(streams)
                client._get_streaming_tool_executor.return_value = StreamingToolExecutor(handler, None, None)
                run = client.agent_loop_stream if native else client.agent_loop_json_mode
                result = run(messages=[{'role': 'user', 'content': 'inspect'}], tools_override=schemas[:2],
                             tool_exposure=exposure, model='test-model', provider='test-provider')
                self.assertTrue(result['ok'])
                self.assertEqual([call.args[0] for call in handler.call_args_list], list(names[:2]))
                links = [event for event in events if event['event_type'] == 'tool_call_link']
                self.assertEqual(
                    [(event['call_id'], event['provider_tool_call_id']) for event in links],
                    [('audit-' + name, 'id-0' if native else '') for name in names[:2]],
                )
                rejected = [event for event in events if event.get('error_code') == 'tool_not_exposed']
                self.assertEqual(
                    [(event['tool'], event['execution_status'], event['provider_tool_call_id']) for event in rejected],
                    [(names[2], 'not_started', 'id-1' if native else '')],
                )
                hits = [event for event in events if event.get('execution_status') == 'cache_hit']
                self.assertEqual([(event['tool'], event['provider_tool_call_id']) for event in hits],
                                 [(names[0], 'id-2' if native else '')])
                mixed = result['tool_calls_history'][-3:]
                self.assertEqual([call['tool_name'] for call in mixed], [names[1], names[2], names[0]])
                self.assertEqual([call['result'].get('result') or call['result'].get('error_code') for call in mixed],
                                 ['value-list_skills', 'tool_not_exposed', 'value-inspect_node'])

    def test_interrupted_receipts_do_not_retry_or_become_user_messages(self):
        import threading
        from houdini_agent.core.streaming_tool_executor import StreamingToolExecutor

        def disconnected(reason):
            yield {"type": "content", "content": "partial reply"}
            raise ConnectionError(reason)

        tools = [dict(type="function", function=dict(name="create_node", description="Create", parameters={}))]
        for native in (False, True):
            cases = ["disconnect", "sensitive", "missing_done", "unknown", "before", "stopped", "active_stop"]
            if native:
                cases.append("summary")  # JSON keeps the tool block as content at the limit.
            for case in cases:
                receipt = dict(success=True, result="created")
                if case == "unknown":
                    receipt.update(success=False, thread_still_running=True)
                if case == "before":
                    receipt.update(success=False, execution_stage="not_started")
                call = self._tool_call_chunk("create", "create_node") if native else {
                    "type": "content", "content": '```json\n{"tool":"create_node","args":{}}\n```'}
                last = {
                    "missing_done": [], "stopped": [{"type": "stopped"}],
                    "disconnect": disconnected("disconnected"),
                    "sensitive": disconnected("token=synthetic-secret body=synthetic-message"),
                }.get(case, [{"type": "error", "error": "HTTP 503" if case != "before" else "failed"}])
                client = self._loop_client([[call, dict(type="done", usage={})], last])
                handler = mock.Mock(return_value=receipt)
                if case == "active_stop":
                    client._stop_event = threading.Event()
                    handler.side_effect = lambda *a, **kw: client.request_stop() or receipt
                client._get_streaming_tool_executor.return_value = StreamingToolExecutor(handler, None, None)
                resume = mock.Mock(return_value="continue")
                run = client.agent_loop_stream if native else client.agent_loop_json_mode
                result = run(messages=[dict(role="user", content="create a grid")], tools_override=tools,
                             model="offline", provider="offline", on_plan_incomplete=resume,
                             max_iterations=1 if case == "summary" else 4)
                self.assertFalse(result["ok"], (case, native))
                if case == "disconnect":
                    self.assertIn("disconnected", result["error"])
                    self.assertIn("核验未完成", result["error"])
                if case == "sensitive":
                    self.assertIn("ConnectionError", result["error"])
                    self.assertNotIn("synthetic", str(result))
                self.assertEqual(bool(result.get("stopped")), case in ("stopped", "active_stop"))
                expected = {"unknown": "unknown", "before": "not_started"}.get(case, "executed")
                self.assertEqual(result["write_status"], expected)
                self.assertEqual(client.chat_stream.call_count, 1 if case == "active_stop" else 2)
                handler.assert_called_once()
                resume.assert_not_called()
                pair = result["new_messages"][:2]
                self.assertEqual([m["role"] for m in pair], ["assistant", "tool"])
                self.assertEqual(pair[0]["tool_calls"][0]["id"], pair[1]["tool_call_id"])
                self.assertNotIn("partial reply", str(pair))
                self.assertEqual(result["tool_calls_history"][0]["result"], receipt)

    def test_native_discovery_refreshes_schemas_only_after_current_response(self):
        from houdini_agent.core.agent_request_assembly import ToolExposureState
        from houdini_agent.core.streaming_tool_executor import StreamingToolExecutor
        from houdini_agent.utils.tool_registry import ToolRegistry

        registry = ToolRegistry()
        schemas = [{"type": "function", "function": {"name": name, "description": name, "parameters": {}}}
                   for name in ("search_tool_contracts", "get_usd_prim_info")]
        registry.register_core_tools(schemas)
        exposure = ToolExposureState(registry, schemas[:1])
        search = {"type": "tool_call", "tool_call": {
            "id": "search-1", "type": "function", "function": {
                "name": "search_tool_contracts", "arguments": '{"query":"get_usd_prim_info","load":true}',
            },
        }}
        guessed = self._tool_call_chunk("guessed", "get_usd_prim_info")
        allowed = self._tool_call_chunk("allowed", "get_usd_prim_info")
        client = self._loop_client([
            [search, guessed, {"type": "done", "usage": {}}],
            [allowed, {"type": "done", "usage": {}}],
            [{"type": "content", "content": "Complete."}, {"type": "done", "usage": {}}],
        ])
        calls = []
        client._tool_executor = lambda name, **args: (
            exposure.load(args["query"]) if name == "search_tool_contracts"
            else calls.append(name) or {"success": True, "result": "inspected"}
        )
        client._get_streaming_tool_executor.return_value = StreamingToolExecutor(
            lambda name, args: client._tool_executor(name, **args), lambda args: {}, lambda args: {},
        )

        result = client.agent_loop_stream(
            messages=[{"role": "user", "content": "inspect USD"}], tool_exposure=exposure,
            tools_override=schemas[:1], model="test-model", provider="test-provider",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(calls, ["get_usd_prim_info"])
        requests = client.chat_stream.call_args_list
        self.assertEqual([tool["function"]["name"] for tool in requests[0].kwargs["tools"]], ["search_tool_contracts"])
        self.assertIn("get_usd_prim_info", {tool["function"]["name"] for tool in requests[1].kwargs["tools"]})
        guessed_result = next(message for message in result["new_messages"] if message.get("tool_call_id") == "guessed")
        self.assertIn("tool_not_exposed", guessed_result["content"])

    @staticmethod
    def _loop_client(streams):
        client = object.__new__(AIClient)
        client._tool_executor = mock.Mock()
        client._tool_executor.execute.return_value = {"success": True}
        client._stop_event = mock.Mock()
        client._stop_event.is_set.return_value = False
        client._stop_event.wait.return_value = False
        client._get_streaming_tool_executor = mock.Mock()
        stream_executor = client._get_streaming_tool_executor.return_value
        stream_executor.reset.return_value = None
        stream_executor.execute_round.return_value = {
            "results_ordered": [{"success": True}],
            "dedup_flags": [False],
            "early_skip_count": 0,
        }
        client._sanitize_working_messages = lambda messages: messages
        client._ensure_context_within_budget = lambda messages, tools, limit: None
        client.chat_stream = mock.Mock(side_effect=[iter(stream) for stream in streams])
        return client

    def test_yolo_continues_first_turn_approval_pause_but_cannot_spin(self):
        from types import SimpleNamespace
        for yolo, expected in ((True, 2), (False, 1)):
            wait = [{"type": "content", "content": "请确认后我再继续执行。"}, {"type": "done", "usage": {}}]
            client = self._loop_client([wait, wait])
            exposure = SimpleNamespace(yolo_mode=yolo, mode="agent", snapshot=lambda: [
                {"type": "function", "function": {"name": "inspect_node"}}])
            result = client.agent_loop_stream(
                messages=[{"role": "user", "content": "检查场景"}], model="gpt-6-sol",
                provider="of3d", tool_exposure=exposure, max_iterations=5)
            self.assertTrue(result["ok"])
            self.assertEqual(client.chat_stream.call_count, expected)
            if yolo:
                messages = client.chat_stream.call_args.kwargs["messages"]
                self.assertTrue(any("[YOLO]" in m.get("content", "") for m in messages))

    def test_yolo_never_resubmits_an_accepted_plan_or_restarts_a_final_answer(self):
        from types import SimpleNamespace
        from houdini_agent.utils.ai_client import _yolo_continuation
        exposure = SimpleNamespace(yolo_mode=True, mode="plan_planning")
        self.assertIsNone(_yolo_continuation(exposure, "All done.", [], -1))
        self.assertTrue(_yolo_continuation(exposure, "Should I proceed?", [], -1))
        history = [{"tool_name": "create_plan", "result": {"success": True}}]
        self.assertIsNone(_yolo_continuation(exposure, "Should I proceed?", history, -1))

    def test_selected_effort_survives_tool_rounds(self):
        for provider, model in (("deepseek", "deepseek-flash"), ("kimi_coding", "k3.2-flash")):
            client = self._loop_client([
                [{"type": "thinking", "content": "test"},
                 {"type": "tool_call", "tool_call": {"id": "call_1", "type": "function",
                  "function": {"name": "inspect_node", "arguments": "{}"}}},
                 {"type": "done", "usage": {}}],
                [{"type": "content", "content": "Complete."}, {"type": "done", "usage": {}}],
            ])
            result = client.agent_loop_stream(
                messages=[{"role": "user", "content": "inspect"}], model=model,
                provider=provider, reasoning_effort="max",
                tools_override=[{"type": "function", "function": {"name": "inspect_node"}}],
            )
            self.assertTrue(result["ok"])
            self.assertEqual(client.chat_stream.call_count, 2)
            for call in client.chat_stream.call_args_list:
                self.assertEqual(call.kwargs["reasoning_effort"], "max")
                self.assertTrue(call.kwargs["enable_thinking"])
            if provider == "deepseek":
                history = client.chat_stream.call_args.kwargs["messages"]
                self.assertTrue(any(m.get("reasoning_content") == "test" for m in history))

    def test_agent_loop_preserves_of3d_reasoning_with_tool_call(self):
        reasoning = {"type": "reasoning", "id": "rs_1", "summary": [],
                     "encrypted_content": "encrypted"}
        client = self._loop_client([
            [{"type": "response_item", "item": reasoning},
             {"type": "tool_call", "tool_call": {"id": "call_1", "type": "function",
              "function": {"name": "inspect_node", "arguments": "{}"}}},
             {"type": "done", "usage": {}}],
            [{"type": "content", "content": "Complete."}, {"type": "done", "usage": {}}],
        ])
        result = client.agent_loop_stream(
            messages=[{"role": "user", "content": "inspect"}], model="gpt-6-sol",
            provider="of3d", tools_override=[{"type": "function", "function": {"name": "inspect_node"}}],
        )
        self.assertTrue(result["ok"])
        next_messages = client.chat_stream.call_args_list[1].kwargs["messages"]
        self.assertIn(reasoning, AIClient._of3d_response_input(next_messages))
        self.assertTrue(any(item.get("type") == "function_call_output"
                            for item in AIClient._of3d_response_input(next_messages)))

    def test_agent_loop_rechecks_once_after_tools_before_finishing(self):
        client = self._loop_client([
            [
                {"type": "tool_call", "tool_call": {
                    "id": "call_1", "type": "function",
                    "function": {"name": "inspect_node", "arguments": "{}"},
                }},
                {"type": "done", "usage": {}},
            ],
            [{"type": "content", "content": "Next I will verify."}, {"type": "done", "usage": {}}],
            [{"type": "content", "content": "Complete."}, {"type": "done", "usage": {}}],
        ])
        resume = mock.Mock(side_effect=["Check completion and continue if needed", None])

        result = client.agent_loop_stream(
            messages=[{"role": "user", "content": "inspect and verify"}],
            model="test-model",
            provider="test-provider",
            tools_override=[{"type": "function", "function": {"name": "inspect_node"}}],
            on_incomplete=resume,
        )

        self.assertTrue(result["ok"])
        self.assertEqual(client.chat_stream.call_count, 3)
        self.assertEqual(resume.call_count, 2)
        self.assertEqual(result["final_content"].strip(), "Complete.")

    def test_agent_loop_does_not_recheck_first_round_plain_answer(self):
        client = self._loop_client([
            [{"type": "content", "content": "Answer."}, {"type": "done", "usage": {}}],
        ])
        resume = mock.Mock(return_value="continue")

        result = client.agent_loop_stream(
            messages=[{"role": "user", "content": "question"}],
            model="test-model",
            provider="test-provider",
            tools_override=[],
            on_incomplete=resume,
        )

        self.assertTrue(result["ok"])
        resume.assert_not_called()
        self.assertEqual(client.chat_stream.call_count, 1)

    @staticmethod
    def _fake_visual_gate():
        gate = mock.Mock()
        def has_image(history):
            return any(call['result'].get('_viewport_image') for call in history)
        gate.next_capture.side_effect = lambda h: None if has_image(h) else (
            'capture_network', {'network_path': '/obj/g'})
        gate.notice.side_effect = lambda h: '' if has_image(h) else '未取得验收图'
        return gate

    def _visual_loop(self, native, rounds):
        # Text is model output; a tuple is an explicit model tool call.
        streams = []
        for i, turn in enumerate(rounds):
            if isinstance(turn, tuple):
                name, args = turn
                chunk = {'type': 'tool_call', 'tool_call': {'id': str(i), 'type': 'function',
                         'function': {'name': name, 'arguments': json.dumps(args)}}} if native else {
                    'type': 'content', 'content': '```json\n' + json.dumps({'tool': name, 'args': args}) + '\n```'}
            else:
                chunk = {'type': 'content', 'content': turn}
            streams.append([chunk, {'type': 'done'}])
        client = self._loop_client(streams)
        schemas = [{'type': 'function', 'function': {'name': name, 'description': name, 'parameters': {}}}
                   for name in ('set_node_position', 'capture_network')]
        options = dict(messages=[{'role': 'user', 'content': '把 OUT 节点移到右边'}], tools_override=schemas,
                       provider='test-provider', model='test-model')
        run = client.agent_loop_stream if native else client.agent_loop_json_mode
        return client, run, options

    def test_visual_trial_pixels_then_selected_parameter_then_final_image(self):
        from houdini_agent.core.visual_acceptance import VisualAcceptance
        from houdini_agent.core.streaming_tool_executor import StreamingToolExecutor
        for native in (True, False):
            with self.subTest(native=native):
                client, run, options = self._visual_loop(native, [
                    ('visual_trial', {'node_path': '/obj/g/s', 'frames': [1, 2], 'goal': 'shape'}),
                    ('set_node_parameter', {'node_path': '/obj/g/s', 'param_name': 'tx', 'value': 1,
                                            'visual_choice': {'trial_id': 'id', 'observation': 'row 2, F2'}}),
                    'unchecked', 'reviewed'])
                options['tools_override'] = [{'type': 'function', 'function': {'name': n,
                    'description': n, 'parameters': {}}} for n in
                    ('visual_trial', 'set_node_parameter', 'capture_viewport')]
                handler = mock.Mock(side_effect=[
                    {'success': True, '_viewport_image': 'sheet', '_image_prompt': 'Compare each column'},
                    {'success': True, 'visual_choice': {'trial_id': 'id'}},
                    {'success': True, 'fingerprint': {'frame': 1}, '_viewport_image': 'final'}])
                client._get_streaming_tool_executor.return_value = StreamingToolExecutor(handler, None, None)
                result = run(**options, visual_gate=VisualAcceptance(True, 'shape'))
                self.assertEqual(result['content'].strip(), 'reviewed')
                self.assertEqual([c.args[0] for c in handler.call_args_list],
                                 ['visual_trial', 'set_node_parameter', 'capture_viewport'])
                sent = client.chat_stream.call_args_list[-1].kwargs['messages']
                urls = [p['image_url']['url'] for m in sent if isinstance(m.get('content'), list)
                        for p in m['content'] if p.get('type') == 'image_url']
                self.assertEqual(urls, ['data:image/jpeg;base64,sheet', 'data:image/jpeg;base64,final'])

    def test_visual_gate_runs_after_continuation_and_publishes_only_review(self):
        from houdini_agent.core.streaming_tool_executor import StreamingToolExecutor

        for native in (True, False):
            with self.subTest(native=native):
                client, run, options = self._visual_loop(native, [
                    ('set_node_position', {}), 'Plan draft', 'Unchecked pass', 'Crossing still visible.'])
                gate = self._fake_visual_gate()
                resume = mock.Mock(side_effect=['Check the plan first', None, None])
                callbacks = mock.Mock()
                image = {'success': True, '_viewport_image': 'encoded', '_image_media_type': 'image/png'}
                handler = mock.Mock(side_effect=[{'success': True}, image])
                client._get_streaming_tool_executor.return_value = StreamingToolExecutor(handler, None, None)
                result = run(**options, visual_gate=gate, on_plan_incomplete=resume,
                             on_content=callbacks.content, on_tool_result=callbacks.result)
                self.assertTrue(result['ok'], result)
                self.assertEqual(handler.call_args_list, [mock.call('set_node_position', {}),
                    mock.call('capture_network', {'network_path': '/obj/g'})])
                callbacks.result.assert_called_with('capture_network', {'network_path': '/obj/g'}, image)
                self.assertEqual(result['iterations'], 4)
                self.assertEqual(gate.next_capture.call_count, 2)
                self.assertEqual(result['content'].strip(), 'Crossing still visible.')
                self.assertEqual(result['final_content'].strip(), 'Crossing still visible.')
                self.assertEqual(''.join(c.args[0] for c in callbacks.content.call_args_list).strip(),
                                 'Crossing still visible.')
                sent = client.chat_stream.call_args_list[-1].kwargs['messages']
                self.assertNotIn('Unchecked pass', str(sent))
                self.assertEqual([p['image_url']['url'] for m in sent if isinstance(m['content'], list)
                                  for p in m['content'] if p['type'] == 'image_url'], ['data:image/png;base64,encoded'])
                if native:
                    call_id = next(m['tool_calls'][0]['id'] for m in sent if m.get('tool_calls') and
                                   m['tool_calls'][0]['function']['name'] == 'capture_network')
                    self.assertTrue(any(m.get('tool_call_id') == call_id for m in sent))

    def test_visual_gate_does_not_dispatch_without_authorization_or_budget(self):
        for native in (True, False):
            for case in ('missing_schema', 'wrong_match', 'load_error', 'stopped', 'max_iterations', 'max_tool_calls'):
                with self.subTest(native=native, case=case):
                    client, run, options = self._visual_loop(native, ['Unchecked pass'])
                    schemas = options['tools_override']
                    gate, exposure, sink = self._fake_visual_gate(), mock.Mock(), mock.Mock()
                    options['tool_exposure'] = exposure
                    exposure.snapshot.return_value = schemas[:1]
                    exposure.load.return_value = {'success': True}  # fuzzy match isn't authorization
                    if case == 'missing_schema':
                        options.update(tool_exposure=None, tools_override=schemas[:1])
                    elif case == 'load_error':
                        exposure.load.side_effect = ValueError('denied')
                    elif case == 'stopped':
                        def stop(**kwargs):
                            client._stop_event.is_set.return_value = True
                            exposure.snapshot.return_value = schemas
                            return {'success': True}
                        exposure.load.side_effect = stop
                    elif case.startswith('max_'):
                        options[case] = 1 if case == 'max_iterations' else 0
                    result = run(**options, visual_gate=gate, on_content=sink)
                    self.assertEqual(result['ok'], case != 'stopped', result)
                    self.assertEqual(result.get('stopped', False), case == 'stopped')
                    if case.startswith('max_'):
                        self.assertEqual(result['stop_reason'], case)
                        exposure.load.assert_not_called()
                    elif case != 'missing_schema':
                        exposure.load.assert_called_once_with(query='capture_network', limit=1)
                    client._get_streaming_tool_executor.return_value.execute_round.assert_not_called()
                    client._tool_executor.assert_not_called()
                    gate.note_unavailable.assert_called_once()
                    self.assertEqual(gate.note_unavailable.call_args.args[0], 'capture_network')
                    self.assertNotIn('Unchecked pass', result['content'])
                    self.assertEqual(result['content'].count('未取得验收图'), 1)
                    self.assertEqual(''.join(c.args[0] for c in sink.call_args_list), result['content'])

    def test_visual_gate_failed_capture_not_replayed_and_existing_image_respected(self):
        for native in (True, False):
            for kind in ('failed', 'no_image', 'existing'):
                with self.subTest(native=native, kind=kind):
                    first = ('capture_network', {'network_path': '/obj/g'}) if kind == 'existing' else 'Unchecked'
                    final = 'Image reviewed' if kind == 'existing' else '没有图。未取得验收图'
                    client, run, options = self._visual_loop(native, [first, final])
                    capture = {'success': kind != 'failed'}
                    if kind == 'existing':
                        capture['_viewport_image'] = 'encoded'
                    gate, sink = self._fake_visual_gate(), mock.Mock()
                    executor = client._get_streaming_tool_executor.return_value.execute_round
                    executor.return_value = {'results_ordered': [capture]}
                    result = run(**options, visual_gate=gate, on_content=sink)
                    executor.assert_called_once()
                    self.assertEqual(result['content'].strip(), final)
                    self.assertEqual(result['final_content'].strip(), final)
                    self.assertEqual(''.join(c.args[0] for c in sink.call_args_list).strip(), final)
                    self.assertEqual(gate.note_unavailable.call_count, int(kind != 'existing'))
                    self.assertEqual(len(result['tool_calls_history']), 1)

    def test_visual_review_finishes_without_forced_correction(self):
        visual_result = {
            "success": True,
            "technical_status": "not_evaluated",
            "visual_status": "pending_model_review",
            "_viewport_image": "encoded",
            "_image_media_type": "image/jpeg",
        }
        native_call = {
            "type": "tool_call",
            "tool_call": {
                "id": "visual-1",
                "type": "function",
                "function": {"name": "visual_review", "arguments": "{}"},
            },
        }
        tool = {"type": "function", "function": {"name": "visual_review", "description": "review", "parameters": {}}}
        for mode in ("native", "json"):
            for verdict in ("pass: technical checks passed; the target is visible",
                            "inconclusive: the target is obstructed"):
                with self.subTest(mode=mode, verdict=verdict):
                    call = native_call if mode == "native" else {
                        "type": "content",
                        "content": '```json\n{"tool":"visual_review","args":{}}\n```',
                    }
                    client = self._loop_client([
                        [call, {"type": "done", "usage": {}}],
                        [{"type": "content", "content": verdict}, {"type": "done", "usage": {}}],
                        [{"type": "content", "content": "unwanted correction"}, {"type": "done", "usage": {}}],
                    ])
                    client._tool_executor = lambda name, **args: visual_result
                    client._get_streaming_tool_executor.return_value.execute_round.return_value = {
                        "results_ordered": [visual_result],
                        "dedup_flags": [False],
                        "early_skip_count": 0,
                    }
                    streamed = []
                    loop = client.agent_loop_stream if mode == "native" else client.agent_loop_json_mode
                    result = loop(
                        messages=[{"role": "user", "content": "Review the completed result"}],
                        model="test-model", provider="test-provider",
                        tools_override=[tool], on_content=streamed.append,
                    )

                    self.assertTrue(result["ok"])
                    self.assertEqual(client.chat_stream.call_count, 2)
                    final_content = result.get("final_content", result["content"])
                    self.assertEqual(final_content.count(verdict), 1)
                    self.assertEqual("".join(streamed).count(verdict), 1)
                    self.assertNotIn("unwanted correction", final_content)
                    self.assertNotIn("unwanted correction", "".join(streamed))
                    review_request = client.chat_stream.call_args_list[1].kwargs["messages"]
                    images = [part for message in review_request
                              if isinstance(message.get("content"), list)
                              for part in message["content"] if part.get("type") == "image_url"]
                    self.assertEqual(len(images), 1)

    def test_large_capture_reaches_next_vision_request_after_archival(self):
        image = 'QUJD' * 6000
        with tempfile.TemporaryDirectory() as tmp:
            store = ToolResultStore(Path(tmp), 'vision')
            for name in ('capture_network', 'capture_viewport', 'visual_review'):
                for large_text in (False, True):
                    raw = {'success': True, 'result': 'x' * (20000 if large_text else 10),
                           '_viewport_image': image, '_image_media_type': 'image/png', '_image_prompt': '检查画面'}
                    received = store.archive_if_large(name, raw)
                    self.assertEqual(bool(received.get('stored')), large_text)
                    if large_text:
                        self.assertEqual(store.describe(received['result_ref'])['tool_name'], name)
                        with self.assertRaises(KeyError):
                            store.read(received['result_ref'], pointer='/_viewport_image')
                    for native in (True, False):
                        with self.subTest(name=name, archived=large_text, native=native):
                            call = self._tool_call_chunk('s', name) if native else {
                                'type': 'content', 'content': '```json\n' + json.dumps({'tool': name, 'args': {}}) + '\n```'}
                            client = self._loop_client([[call, {'type': 'done'}],
                                [{'type': 'content', 'content': 'Reviewed.'}, {'type': 'done'}]])
                            client._get_streaming_tool_executor.return_value.execute_round.return_value = {
                                'results_ordered': [received], 'dedup_flags': [False]}
                            client._tool_executor = lambda *args, **kwargs: received
                            run = client.agent_loop_stream if native else client.agent_loop_json_mode
                            result = run(messages=[{'role': 'user', 'content': 'Review'}], model='test-model',
                                         provider='test-provider', supports_vision=True, tools_override=[
                                             {'type': 'function', 'function': {'name': name, 'description': '截图', 'parameters': {}}}])
                            self.assertTrue(result['ok'], result)
                            messages = client.chat_stream.call_args_list[1].kwargs['messages']
                            images = [part['image_url']['url'] for m in messages if isinstance(m['content'], list)
                                      for part in m['content'] if part['type'] == 'image_url']
                            self.assertEqual(images, ['data:image/png;base64,' + image])
                            self.assertNotIn(image, client._compress_tool_result(name, received))

    def test_viewport_batch_keeps_all_tool_results_before_images(self):
        cases = (
            ("visual_review", "update_todo"),
            ("update_todo", "capture_viewport", "inspect_node"),
            ("update_todo", "visual_review"),
            ("visual_review", "capture_viewport", "inspect_node"),
        )
        for names in cases:
            for supports_vision in (True, False):
                with self.subTest(names=names, supports_vision=supports_vision):
                    calls = [self._tool_call_chunk("batch-%s" % index, name)
                             for index, name in enumerate(names)]
                    results = []
                    expected_images = []
                    for index, name in enumerate(names):
                        result = {"success": True, "result": "result-%s" % index}
                        if name in ("visual_review", "capture_viewport"):
                            result.update({
                                "_viewport_image": "image-%s" % index,
                                "_image_media_type": "image/png",
                                "_image_prompt": "Review capture %s" % index,
                            })
                            expected_images.append("data:image/png;base64,image-%s" % index)
                        elif name == "inspect_node":
                            result = {"success": False, "error": "result-%s" % index}
                        results.append(result)
                    client = self._loop_client([
                        calls + [{"type": "done", "usage": {}}],
                        [{"type": "content", "content": "Reviewed."}, {"type": "done", "usage": {}}],
                    ])
                    del client._sanitize_working_messages
                    client._get_streaming_tool_executor.return_value.execute_round.return_value = {
                        "results_ordered": results,
                        "dedup_flags": [False] * len(names),
                    }
                    result = client.agent_loop_stream(
                        messages=[{"role": "user", "content": "Review"}],
                        model="test-model", provider="test-provider",
                        tools_override=[{"type": "function", "function": {"name": name}}
                                        for name in set(names)],
                        supports_vision=supports_vision,
                    )

                    self.assertTrue(result["ok"])
                    request = client.chat_stream.call_args_list[1].kwargs["messages"]
                    for messages in (request, result["new_messages"]):
                        start = next(index for index, message in enumerate(messages)
                                     if message.get("tool_calls"))
                        tool_messages = messages[start + 1:start + 1 + len(names)]
                        self.assertEqual([message["role"] for message in tool_messages],
                                         ["tool"] * len(names))
                        self.assertEqual([message["tool_call_id"] for message in tool_messages],
                                         ["batch-%s" % index for index in range(len(names))])
                        self.assertEqual(sum(message["role"] == "tool" for message in messages), len(names))
                        for index, message in enumerate(tool_messages):
                            self.assertIn("result-%s" % index, message["content"])
                        images = [part["image_url"]["url"] for message in messages
                                  if isinstance(message.get("content"), list)
                                  for part in message["content"] if part.get("type") == "image_url"]
                        self.assertEqual(images, expected_images if supports_vision else [])

    @staticmethod
    def _tool_call_chunk(call_id, name="inspect_node"):
        return {"type": "tool_call", "tool_call": {
            "id": call_id, "type": "function",
            "function": {"name": name, "arguments": "{}"},
        }}

    def test_agent_loop_thinking_tracks_recovery_and_resets_after_success(self):
        cases = [
            (True, 0, [True, False]),
            (True, 1, [True, True, False]),
            (True, 2, [True, True, True, False]),
            (False, 0, [False, False]),
            (False, 1, [False, False, False]),
            (False, 2, [False, False, False, False]),
        ]
        for enabled, retry_count, expected in cases:
            with self.subTest(enabled=enabled, retry_count=retry_count):
                streams = [
                    [{"type": "error", "error": "context_length_exceeded"}]
                    for _ in range(retry_count)
                ]
                streams.extend([
                    [self._tool_call_chunk("a"), {"type": "done", "usage": {}}],
                    [{"type": "content", "content": "Complete."}, {"type": "done", "usage": {}}],
                ])
                client = self._loop_client(streams)
                client._progressive_trim = mock.Mock(
                    side_effect=lambda messages, *args, **kwargs: messages
                )

                result = client.agent_loop_stream(
                    messages=[{"role": "user", "content": "inspect"}],
                    model="test-model",
                    provider="test-provider",
                    tools_override=[],
                    enable_thinking=enabled,
                )

                self.assertTrue(result["ok"])
                self.assertEqual(
                    [call.kwargs["enable_thinking"] for call in client.chat_stream.call_args_list],
                    expected,
                )
                self.assertEqual(len(result["tool_calls_history"]), 1)

    def test_agent_loop_backoff_can_stop_without_losing_completed_work(self):
        for stop_after in (1, 2, 3, None):
            with self.subTest(stop_after=stop_after):
                client = self._loop_client([
                    [self._tool_call_chunk("a"), {"type": "done", "usage": {
                        "prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18,
                    }}],
                    *[
                        [
                            {"type": "content", "content": f"Attempt {attempt}."},
                            {"type": "error", "error": "HTTP 503 service unavailable"},
                        ]
                        for attempt in (1, 2, 3)
                    ],
                    [{"type": "content", "content": "Complete."}, {"type": "done", "usage": {}}],
                ])
                client._progressive_trim = mock.Mock(
                    side_effect=lambda messages, *args, **kwargs: messages
                )

                def wait_for_retry(timeout):
                    if client._stop_event.wait.call_count == stop_after:
                        client._stop_event.is_set.return_value = True
                        return True
                    return False

                client._stop_event.wait.side_effect = wait_for_retry
                with mock.patch("houdini_agent.utils.ai_client.time.sleep") as sleep:
                    result = client.agent_loop_stream(
                        messages=[{"role": "user", "content": "inspect"}],
                        model="test-model",
                        provider="test-provider",
                        tools_override=[],
                        max_iterations=4 if stop_after else 5,
                    )

                attempts = stop_after or 3
                self.assertEqual(
                    client._stop_event.wait.call_args_list,
                    [mock.call(timeout) for timeout in (5, 10, 15)[:attempts]],
                )
                sleep.assert_not_called()
                self.assertEqual(len(result["tool_calls_history"]), 1)
                tool_messages = [message for message in result["new_messages"] if message["role"] == "tool"]
                self.assertEqual([message["tool_call_id"] for message in tool_messages], ["a"])
                self.assertEqual(result["usage"]["total_tokens"], 18)
                if stop_after:
                    self.assertFalse(result["ok"])
                    self.assertTrue(result["stopped"])
                    self.assertNotIn("stop_reason", result)
                    self.assertEqual(result["content"], "\n\n".join(
                        f"Attempt {attempt}." for attempt in range(1, stop_after + 1)
                    ))
                    self.assertEqual(result["final_content"].strip(), f"Attempt {stop_after}.")
                    self.assertEqual(client.chat_stream.call_count, stop_after + 1)
                    self.assertEqual(client._progressive_trim.call_count, max(0, stop_after - 2))
                else:
                    self.assertTrue(result["ok"])
                    self.assertEqual(result["final_content"].strip(), "Complete.")
                    self.assertEqual(client.chat_stream.call_count, 5)
                    self.assertEqual(client._progressive_trim.call_count, 2)

    def test_agent_loop_backoff_keeps_three_retry_limit(self):
        client = self._loop_client([
            [{"type": "error", "error": "HTTP 503 service unavailable"}]
            for _ in range(4)
        ])
        client._progressive_trim = mock.Mock(
            side_effect=lambda messages, *args, **kwargs: messages
        )

        result = client.agent_loop_stream(
            messages=[{"role": "user", "content": "inspect"}],
            model="test-model",
            provider="test-provider",
            tools_override=[],
        )

        self.assertFalse(result["ok"])
        self.assertFalse(result.get("stopped", False))
        self.assertEqual(client.chat_stream.call_count, 4)
        self.assertEqual(client._stop_event.wait.call_args_list, [
            mock.call(5), mock.call(10), mock.call(15),
        ])
        client._get_streaming_tool_executor.return_value.execute_round.assert_not_called()

    def test_auto_falls_back_once_after_explicit_native_tools_rejection(self):
        schemas = [{"type": "function", "function": {
            "name": "inspect_node", "description": "Inspect a node", "parameters": {},
        }}]
        stream_error = {"type": "error", "error": "HTTP 400: This model does not support tools",
                        "native_tools_unsupported": True}
        client = self._loop_client([
            [stream_error],
            [{"type": "content", "content": '```json\n{"tool":"inspect_node","args":{}}\n```'},
             {"type": "done", "usage": {}}],
            [{"type": "content", "content": "Complete."}, {"type": "done", "usage": {}}],
        ])
        on_incomplete = mock.Mock(return_value=None)

        result = client.agent_loop_auto(
            messages=[{"role": "user", "content": "inspect"}],
            model="test-model", tools_override=schemas, on_incomplete=on_incomplete,
        )

        self.assertTrue(result["ok"])
        self.assertIn("Complete.", result["content"])
        self.assertEqual([call.kwargs["tools"] for call in client.chat_stream.call_args_list],
                         [schemas, None, None])
        executor = client._get_streaming_tool_executor.return_value
        executor.execute_round.assert_called_once()
        self.assertEqual(result["tool_calls_history"][0]["tool_name"], "inspect_node")
        on_incomplete.assert_called_once()

    def test_auto_does_not_fall_back_after_native_output_or_tool_dispatch(self):
        schemas = [{"type": "function", "function": {"name": "inspect_node"}}]
        stream_error = {"type": "error", "error": "HTTP 400: This model does not support tools",
                        "native_tools_unsupported": True}
        scenarios = (
            ("content", [[{"type": "content", "content": "Inspecting."}, stream_error]], 0),
            ("tool_args", [[{"type": "tool_args_delta", "name": "inspect_node"}, stream_error]], 0),
            ("dispatched", [[self._tool_call_chunk("a"), {"type": "done", "usage": {}}], [stream_error]], 1),
        )
        for name, streams, execution_count in scenarios:
            with self.subTest(name=name):
                client = self._loop_client(streams + [[stream_error]] * 3)
                client.agent_loop_json_mode = mock.Mock()
                result = client.agent_loop_auto(
                    messages=[{"role": "user", "content": "inspect"}], model="test-model", tools_override=schemas,
                )

                self.assertFalse(result["ok"])
                client.agent_loop_json_mode.assert_not_called()
                executor = client._get_streaming_tool_executor.return_value
                self.assertEqual(executor.execute_round.call_count, execution_count)

    def test_of3d_reasoning_tool_incompatibility_does_not_retry(self):
        errors = (
            "HTTP 400: Function tools with reasoning_effort are not supported for "
            "gpt-6.1-sol in /v1/chat/completions. To use function tools, use "
            "/v1/responses or set reasoning_effort to 'none'.",
            "HTTP 400: Unsupported value: 'reasoning_effort' does not support "
            "'none' with this model. Supported values are: 'low', 'medium', 'high', and 'xhigh'.",
        )
        for error in errors:
            with self.subTest(error=error):
                client = self._loop_client([[{"type": "error", "error": error}]])
                result = client.agent_loop_stream(
                    messages=[{"role": "user", "content": "inspect"}],
                    model="gpt-6.1-sol", provider="of3d",
                    tools_override=[{"type": "function", "function": {"name": "inspect"}}],
                )
                self.assertFalse(result["ok"])
                self.assertEqual(result["error"], error)
                self.assertEqual(client.chat_stream.call_count, 1)

    def test_tool_call_limit_stops_before_executing_and_pairs_every_call(self):
        client = self._loop_client([
            [self._tool_call_chunk("a"), self._tool_call_chunk("b"), {"type": "done", "usage": {}}],
        ])
        streamed = []

        result = client.agent_loop_stream(
            messages=[{"role": "user", "content": "go"}],
            model="test-model",
            provider="test-provider",
            tools_override=[],
            on_content=streamed.append,
            max_tool_calls=1,
        )

        client._get_streaming_tool_executor.return_value.execute_round.assert_not_called()
        self.assertEqual(result["stop_reason"], "max_tool_calls")
        tool_msgs = [m for m in result["new_messages"] if m.get("role") == "tool"]
        self.assertEqual({m["tool_call_id"] for m in tool_msgs}, {"a", "b"})
        self.assertTrue(all("未执行" in m["content"] for m in tool_msgs))
        self.assertTrue(any("继续" in s for s in streamed))

    def test_tool_call_budget_admits_or_skips_whole_round_in_both_protocols(self):
        from houdini_agent.core.agent_request_assembly import ToolExposureState
        from houdini_agent.core.streaming_tool_executor import StreamingToolExecutor
        from houdini_agent.utils.tool_registry import ToolRegistry

        names = ['inspect_node', 'list_skills', 'read_detail', 'read_summary']
        schemas = [{'type': 'function', 'function': {'name': name, 'parameters': {}}} for name in names]
        registry = ToolRegistry()
        registry.register_core_tools(schemas)
        for native in (True, False):
            for batch_size in (2, 3):
                with self.subTest(native=native, batch_size=batch_size):
                    batch = names[1:1 + batch_size]
                    streams = []
                    for requested in ([names[0]], batch):
                        if native:
                            chunks = [self._tool_call_chunk('id-' + name, name) for name in requested]
                        else:
                            chunks = [{'type': 'content', 'content': '\n'.join(
                                '```json\n{"tool":"%s","args":{}}\n```' % name for name in requested)}]
                        streams.append(chunks + [{'type': 'done'}])
                    streams.append([{'type': 'content', 'content': 'Complete.'}, {'type': 'done'}])
                    client = self._loop_client(streams)
                    handler = mock.Mock(return_value={'success': True, 'result': 'inspected'})
                    client._get_streaming_tool_executor.return_value = StreamingToolExecutor(handler, None, None)
                    exposure = ToolExposureState(registry, schemas)
                    run = client.agent_loop_stream if native else client.agent_loop_json_mode
                    with mock.patch.object(exposure, 'record_skip', wraps=exposure.record_skip) as skipped:
                        result = run(messages=[{'role': 'user', 'content': 'inspect'}], tools_override=schemas,
                                     tool_exposure=exposure, model='test-model', provider='test-provider', max_tool_calls=3)
                    if batch_size == 2:
                        self.assertEqual([call.args[0] for call in handler.call_args_list], names[:3])
                        self.assertNotEqual(result.get('stop_reason'), 'max_tool_calls')
                        skipped.assert_not_called()
                    else:
                        handler.assert_called_once_with(names[0], {})
                        self.assertEqual(result['stop_reason'], 'max_tool_calls')
                        self.assertEqual(skipped.call_args_list, [mock.call(name, 'tool_limit', 'id-' + name)
                            if native else mock.call(name, 'tool_limit') for name in batch])

    def test_max_iterations_reports_visible_stop_reason(self):
        tool_round = [self._tool_call_chunk("a"), {"type": "done", "usage": {}}]
        summary = [{"type": "content", "content": "summary"}, {"type": "done", "usage": {}}]
        client = self._loop_client([tool_round, tool_round, summary])
        streamed = []

        result = client.agent_loop_stream(
            messages=[{"role": "user", "content": "go"}],
            model="test-model",
            provider="test-provider",
            tools_override=[],
            on_content=streamed.append,
            max_iterations=2,
        )

        self.assertEqual(result["stop_reason"], "max_iterations")
        self.assertIn("继续", result["final_content"])
        self.assertTrue(any("继续" in s for s in streamed))

    def test_max_iterations_summarizes_after_progress_content(self):
        tool_round = [
            {"type": "content", "content": "正在检查场景。"},
            self._tool_call_chunk("a"),
            {"type": "done", "usage": {}},
        ]
        summary = [{"type": "content", "content": "检查完成，节点尚未接入求解器。"},
                   {"type": "done", "usage": {}}]
        client = self._loop_client([tool_round, summary])

        result = client.agent_loop_stream(
            messages=[{"role": "user", "content": "检查连接"}],
            model="test-model",
            provider="test-provider",
            tools_override=[],
            max_iterations=1,
        )

        self.assertEqual(client.chat_stream.call_count, 2)
        summary_request = client.chat_stream.call_args.kwargs
        self.assertIsNone(summary_request["tools"])
        self.assertIsNone(summary_request["tool_choice"])
        self.assertIn("节点尚未接入求解器", result["final_content"])
        self.assertEqual(result["stop_reason"], "max_iterations")

    def test_agent_loop_summary_preserves_user_thinking_setting(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                client = self._loop_client([
                    [self._tool_call_chunk("a"), {"type": "done", "usage": {}}],
                    [{"type": "content", "content": "Summary."}, {"type": "done", "usage": {}}],
                ])

                result = client.agent_loop_stream(
                    messages=[{"role": "user", "content": "inspect"}],
                    model="test-model",
                    provider="test-provider",
                    tools_override=[],
                    enable_thinking=enabled,
                    max_iterations=1,
                )

                self.assertTrue(result["ok"])
                self.assertEqual(result["stop_reason"], "max_iterations")
                self.assertEqual(client.chat_stream.call_count, 2)
                summary_request = client.chat_stream.call_args.kwargs
                self.assertIs(summary_request.get("enable_thinking"), enabled)
                self.assertIsNone(summary_request["tools"])
                self.assertIsNone(summary_request["tool_choice"])
                self.assertEqual(summary_request["max_tokens"], 500)

    def test_agent_loop_summary_cancellation_preserves_work_without_limit_notice(self):
        modes = ("before", "before_without_summary", "stopped", "event_done", "event_empty", "content_callback")
        for mode in modes:
            with self.subTest(mode=mode):
                def summary_stream():
                    yield {"type": "content", "content": "Partial summary."}
                    if mode == "stopped":
                        yield {"type": "stopped"}
                    elif mode == "content_callback":
                        yield {"type": "content", "content": "Unexpected."}
                    else:
                        client.request_stop()
                        if mode == "event_done":
                            yield {"type": "done", "usage": {}}

                tool_round = [self._tool_call_chunk("a"), {"type": "done", "usage": {
                    "prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18,
                }}]
                if mode == "before_without_summary":
                    tool_round.insert(0, {"type": "content", "content": "Working."})
                client = self._loop_client([tool_round, summary_stream()])
                client._stop_event = threading.Event()
                streamed = []

                def on_content(content):
                    streamed.append(content)
                    if mode == "content_callback":
                        client.request_stop()

                result = client.agent_loop_stream(
                    messages=[{"role": "user", "content": "inspect"}],
                    model="test-model",
                    provider="test-provider",
                    tools_override=[],
                    on_content=on_content,
                    on_tool_result=(
                        lambda *args: client.request_stop()
                    ) if mode.startswith("before") else None,
                    max_iterations=1,
                )

                self.assertFalse(result["ok"])
                self.assertTrue(result["stopped"])
                self.assertNotIn("stop_reason", result)
                if mode.startswith("before"):
                    expected_content = "Working." if mode == "before_without_summary" else ""
                    self.assertEqual(client.chat_stream.call_count, 1)
                    self.assertEqual(result["final_content"], "")
                else:
                    expected_content = "Partial summary."
                    self.assertEqual(client.chat_stream.call_count, 2)
                    self.assertEqual(result["final_content"], expected_content)
                self.assertEqual(result["content"], expected_content)
                self.assertEqual("".join(streamed), expected_content)
                self.assertEqual(result["iterations"], 1)
                self.assertEqual(result["usage"]["total_tokens"], 18)
                self.assertEqual(len(result["tool_calls_history"]), 1)
                tool_messages = [message for message in result["new_messages"] if message["role"] == "tool"]
                self.assertEqual([message["tool_call_id"] for message in tool_messages], ["a"])

    def test_near_iteration_limit_injects_wrap_up_hint_once(self):
        tool_round = [self._tool_call_chunk("a"), {"type": "done", "usage": {}}]
        summary = [{"type": "content", "content": "summary"}, {"type": "done", "usage": {}}]
        client = self._loop_client([tool_round, tool_round, tool_round, summary])

        result = client.agent_loop_stream(
            messages=[{"role": "user", "content": "go"}],
            model="test-model",
            provider="test-provider",
            tools_override=[],
            enable_thinking=False,
            max_iterations=3,
        )

        tool_msgs = [m for m in result["new_messages"] if m.get("role") == "tool"]
        hinted = [m for m in tool_msgs if "上限" in m["content"]]
        self.assertEqual(len(hinted), 1)

    def test_three_fully_cached_readonly_batches_stop_with_summary(self):
        tool_names = [
            "inspect_node",
            "get_node_connections",
            "get_node_parameters",
            "get_network_structure",
            "check_errors",
            "get_scene_snapshot",
        ]

        def tool_round(round_index):
            chunks = [
                self._tool_call_chunk(f"{round_index}-{index}", name)
                for index, name in enumerate(tool_names)
            ]
            return chunks + [{"type": "done", "usage": {}}]

        summary = [{"type": "content", "content": "没有获得新证据，停止重复查询。"},
                   {"type": "done", "usage": {}}]
        client = self._loop_client([tool_round(index) for index in range(4)] + [summary])
        executor = client._get_streaming_tool_executor.return_value
        results = [{"success": True, "result": name} for name in tool_names]
        executor.execute_round.side_effect = [
            {"results_ordered": results, "dedup_flags": [False] * 6,
             "dedup_hit_count": 0, "early_skip_count": 0},
            *[
                {"results_ordered": results, "dedup_flags": [True] * 6,
                 "dedup_hit_count": 6, "early_skip_count": 0}
                for _ in range(3)
            ],
        ]

        result = client.agent_loop_stream(
            messages=[{"role": "user", "content": "检查场景问题"}],
            model="test-model",
            provider="test-provider",
            tools_override=[],
            max_iterations=15,
        )

        self.assertEqual(executor.execute_round.call_count, 4)
        self.assertEqual(client.chat_stream.call_count, 5)
        self.assertEqual(result["stop_reason"], "no_progress")
        self.assertIn("没有获得新证据", result["final_content"])

    def test_loop_abort_keeps_real_results_of_already_executed_calls(self):
        client = self._loop_client([
            [self._tool_call_chunk("a"), self._tool_call_chunk("b"), {"type": "done", "usage": {}}],
        ])
        client._get_streaming_tool_executor.return_value.execute_round.return_value = {
            "results_ordered": [
                {"success": True, "result": "RESULT_A"},
                {"success": True, "result": "RESULT_B"},
            ],
            "dedup_flags": [False, False],
            "early_skip_count": 0,
        }
        client._tool_loop_abort_reason = mock.Mock(return_value="loop detected")

        result = client.agent_loop_stream(
            messages=[{"role": "user", "content": "go"}],
            model="test-model",
            provider="test-provider",
            tools_override=[],
        )

        tool_msgs = {m["tool_call_id"]: m["content"] for m in result["new_messages"] if m.get("role") == "tool"}
        self.assertIn("RESULT_A", tool_msgs.get("a", ""))
        self.assertIn("RESULT_B", tool_msgs.get("b", ""))
        self.assertEqual(len(result["tool_calls_history"]), 2)
    def test_tool_loop_breaker_preserves_behavior_in_native_and_json(self):
        inspect = ("inspect_node", {"node_path": "/obj/geo1", "detail": True})
        reordered = ("inspect_node", {"detail": True, "node_path": "/obj/geo1"})
        snapshot = ("get_scene_snapshot", {})
        skill_searches = [("list_skills", {"query": str(index)}) for index in range(8)]
        distinct_inspections = [("inspect_node", {"node_path": f"/obj/geo{index}"}) for index in range(8)]
        scenarios = (
            ("repeat", [[inspect], [reordered], [inspect], [reordered, snapshot]], "重复调用循环"),
            ("alternate", [[inspect, snapshot, inspect], [snapshot, inspect, snapshot, inspect]], "重复调用循环"),
            ("skill_budget", [skill_searches[:7], skill_searches[7:]], "Skill 发现预算"),
            ("normal_batch", [distinct_inspections], None),
        )
        for native in (True, False):
            for scenario, rounds, reason in scenarios:
                with self.subTest(native=native, scenario=scenario):
                    streams, outcomes, expected = [], [], []
                    for round_index, calls in enumerate(rounds):
                        chunks, results = [], []
                        for call_index, (name, args) in enumerate(calls):
                            call_id = f"call-{round_index}-{call_index}"
                            result_text = f"RESULT_{round_index}_{call_index}"
                            expected.append((call_id, name, result_text))
                            results.append({"success": True, "result": result_text})
                            if native:
                                chunk = self._tool_call_chunk(call_id, name)
                                chunk["tool_call"]["function"]["arguments"] = json.dumps(args)
                                chunks.append(chunk)
                            else:
                                content = json.dumps({"tool": name, "args": args})
                                chunks.append({"type": "content", "content": f"```json\n{content}\n```\n"})
                        streams.append(chunks + [{"type": "done", "usage": {}}])
                        outcomes.append({"results_ordered": results, "dedup_flags": [False] * len(results)})
                    if reason is None:
                        streams.append([{"type": "content", "content": "Complete."}, {"type": "done", "usage": {}}])
                    client = self._loop_client(streams)
                    client._get_streaming_tool_executor.return_value.execute_round.side_effect = outcomes
                    scripted_stream = client.chat_stream
                    sent_contents = []

                    def capture_stream(**kwargs):
                        sent_contents.append(str([message.get("content") for message in kwargs["messages"]]))
                        return scripted_stream(**kwargs)

                    client.chat_stream = capture_stream
                    run = client.agent_loop_stream if native else client.agent_loop_json_mode
                    events = []
                    result = run(messages=[{"role": "user", "content": "Inspect the scene"}],
                                 on_tool_call=lambda name, args: events.append(("call", name, args)),
                                 on_tool_result=lambda name, args, res: events.append(("result", name, args, res)),
                                 model="test-model", provider="test-provider", tools_override=[])

                    self.assertTrue(result["ok"])
                    self.assertEqual(len(sent_contents), len(streams))
                    self.assertIn(reason or "Complete.", result["content"])
                    self.assertEqual(events, [event for entry in result["tool_calls_history"] for event in (
                        ("call", entry["tool_name"], entry["arguments"]),
                        ("result", entry["tool_name"], entry["arguments"], entry["result"]),
                    )])
                    self.assertEqual(
                        [(entry["tool_name"], entry["result"]["result"]) for entry in result["tool_calls_history"]],
                        [(name, text) for _, name, text in expected],
                    )
                    if native:
                        tool_messages = [msg for msg in result["new_messages"] if msg.get("role") == "tool"]
                        self.assertEqual([msg["tool_call_id"] for msg in tool_messages],
                                         [call_id for call_id, _, _ in expected])
                        for msg, (_, _, text) in zip(tool_messages, expected):
                            self.assertIn(text, msg["content"])
                    if scenario == "repeat":
                        self.assertNotIn("[循环检测]", sent_contents[2])
                        self.assertIn("已连续 3 次", sent_contents[3])


    def test_lexical_embedder_does_not_probe_semantic_model(self):
        with mock.patch.object(LocalEmbedder, "_try_load_model") as try_load:
            embedder = LocalEmbedder(load_semantic_model=False)

        try_load.assert_not_called()
        self.assertEqual(embedder._backend, "fallback")

    def test_gpt5_models_use_default_temperature(self):
        self.assertTrue(AIClient.requires_temperature_one("gpt-5.6"))
        self.assertTrue(AIClient.requires_temperature_one("gpt-5.3-codex"))
        self.assertEqual(AIClient._payload_temperature("gpt-5.6", 0.17), 1)

    def test_legacy_kimi_k3_display_id_normalizes_to_api_model(self):
        self.assertEqual(AIClient._normalize_model_id("k3[1m]"), "k3")
        self.assertEqual(AIClient._normalize_model_id(" k3 "), "k3")
        self.assertTrue(AIClient.requires_temperature_one(AIClient._normalize_model_id("k3[1m]")))

    def test_regular_models_keep_clamped_temperature(self):
        self.assertFalse(AIClient.requires_temperature_one("chatgpt-4o-latest"))
        self.assertEqual(AIClient._payload_temperature("chatgpt-4o-latest", 1.7), 1.0)

    def test_deepseek_v4_detection_includes_siliconflow_names(self):
        cases = {
            "deepseek-flash": (True, False),
            "deepseek-v4-pro": (True, True),
            "deepseek-v4-flash": (True, False),
            "deepseek-ai/DeepSeek-V4-Pro": (True, True),
            "deepseek-ai/DeepSeek-V4-Flash": (True, False),
            "deepseek-ai/DeepSeek-R1": (False, False),
        }
        for model, expected in cases.items():
            with self.subTest(model=model):
                self.assertEqual(
                    (AIClient._is_deepseek_v4_model(model), AIClient._is_deepseek_v4_pro_model(model)),
                    expected,
                )

    def test_simple_create_node_success_does_not_force_think(self):
        hint = AIClient._thinking_followup_hint(
            True,
            False,
            [_call("create_node", {"node_type": "box"})],
            [{"success": True, "result": "✓/obj/geo1/box1"}],
            1,
        )
        self.assertNotIn("必须以 <think>", hint)
        self.assertIn("直接简短总结", hint)

    def test_connect_nodes_success_uses_brief_hint_only(self):
        hint = AIClient._thinking_followup_hint(
            True,
            False,
            [_call("connect_nodes", {"from_path": "/obj/geo1/box1", "to_path": "/obj/geo1/null1"})],
            [{"success": True}],
            2,
        )
        self.assertNotIn("必须以 <think>", hint)
        self.assertIn("1-3 行简短 <think>", hint)

    def test_failed_tool_keeps_error_recovery_guidance(self):
        hint = AIClient._thinking_followup_hint(
            True,
            True,
            [_call("connect_nodes", {"from_path": "/obj/geo1/box1"})],
            [{"success": False, "error": "Missing required to_path"}],
            1,
        )
        self.assertIn("无需调用check_errors", hint)
        self.assertIn("修正参数", hint)
        self.assertNotIn("必须以 <think>", hint)

    def test_thinking_disabled_returns_no_hint(self):
        hint = AIClient._thinking_followup_hint(
            False,
            True,
            [_call("connect_nodes")],
            [{"success": False}],
            1,
        )
        self.assertEqual(hint, "")

    def test_tool_result_compression_redacts_secrets_before_llm(self):
        client = object.__new__(AIClient)
        compressed = AIClient._compress_tool_result(
            client,
            "execute_shell",
            {"success": True, "result": "token=abc123456789\nsecret=sk-testsecret1234567890"},
        )
        self.assertIn("[REDACTED]", compressed)
        self.assertNotIn("abc123456789", compressed)
        self.assertNotIn("sk-testsecret", compressed)

    def test_archived_tool_result_can_be_read_from_model_visible_reference(self):
        client = object.__new__(AIClient)
        with tempfile.TemporaryDirectory() as directory:
            store = ToolResultStore(Path(directory), "archive-replay", threshold=20)
            archived = store.archive_if_large(
                "get_scene_snapshot",
                {"success": True, "result": {"nodes": ["/obj/geo1/OUT"]}},
            )

            visible = AIClient._compress_tool_result(client, "get_scene_snapshot", archived)

            self.assertIn(archived["result_ref"], visible)
            reference = json.loads(visible)
            page = store.read(reference["result_ref"], pointer="/result/nodes", limit=100)
            visible_page = AIClient._compress_tool_result(client, "read_tool_result", page)
            self.assertIn("/obj/geo1/OUT", visible_page)
            self.assertEqual(json.loads(visible_page)["next_offset"], None)

    def test_archived_failure_keeps_status_and_all_error_pages(self):
        client = object.__new__(AIClient)
        error = "cook failed: " + "missing cache " * 20
        with tempfile.TemporaryDirectory() as directory:
            store = ToolResultStore(Path(directory), "failed-archive", threshold=20)
            archived = store.archive_if_large("inspect_node", {"success": False, "error": error})
            visible = json.loads(AIClient._compress_tool_result(client, "inspect_node", archived))
            self.assertFalse(visible["success"])
            offset = 0
            pages = []
            while offset is not None:
                page = store.read(visible["result_ref"], pointer="/error", offset=offset, limit=23)
                rendered = json.loads(AIClient._compress_tool_result(client, "read_tool_result", page))
                self.assertEqual(rendered["pointer"], "/error")
                self.assertEqual(rendered["offset"], offset)
                pages.append(rendered["content"])
                offset = rendered["next_offset"]
                if offset is not None:
                    self.assertGreater(offset, rendered["offset"])
            self.assertGreater(len(pages), 1)
            self.assertEqual(json.loads("".join(pages)), error)

    def test_archived_page_redacts_secrets_before_llm(self):
        client = object.__new__(AIClient)
        rendered = AIClient._compress_tool_result(client, "read_tool_result", {
            "success": True, "result_ref": "res_" + "a" * 32,
            "content": "token=abc123456789\nsecret=sk-testsecret1234567890",
            "offset": 0, "next_offset": None,
        })
        self.assertIn("[REDACTED]", rendered)
        self.assertNotIn("abc123456789", rendered)
        self.assertNotIn("sk-testsecret", rendered)

    def test_agent_loop_replays_real_archive_and_page_results(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ToolResultStore(Path(directory), "loop-replay", threshold=20)
            archived = store.archive_if_large(
                "get_scene_snapshot", {"success": True, "result": "missing cache, annotation only"},
            )
            page = store.read(archived["result_ref"], pointer="/result", limit=100)
            client = self._loop_client([
                [self._tool_call_chunk("archive", "get_scene_snapshot"), {"type": "done", "usage": {}}],
                [{"type": "tool_call", "tool_call": {
                    "id": "read", "type": "function", "function": {
                        "name": "read_tool_result", "arguments": json.dumps({
                            "result_ref": archived["result_ref"], "pointer": "/result",
                        }),
                    },
                }}, {"type": "done", "usage": {}}],
                [{"type": "content", "content": "Annotation complete; cache still missing."},
                 {"type": "done", "usage": {}}],
            ])
            executor = client._get_streaming_tool_executor.return_value
            executor.execute_round.side_effect = [
                {"results_ordered": [payload], "dedup_flags": [False], "early_skip_count": 0}
                for payload in (archived, page)
            ]

            result = client.agent_loop_stream(
                messages=[{"role": "user", "content": "Inspect missing cache; annotation only."}],
                model="test-model", provider="test-provider",
                tools_override=[{"type": "function", "function": {"name": name}}
                                for name in ("get_scene_snapshot", "read_tool_result")],
            )

            self.assertTrue(result["ok"])
            tools = [message for message in result["new_messages"] if message["role"] == "tool"]
            self.assertEqual([message["tool_call_id"] for message in tools], ["archive", "read"])
            self.assertIn(archived["result_ref"], tools[0]["content"])
            self.assertIn("missing cache, annotation only", tools[1]["content"])
            self.assertEqual(executor.execute_round.call_count, 2)

    def test_tool_result_compression_normalizes_invalid_shape(self):
        client = object.__new__(AIClient)
        compressed = AIClient._compress_tool_result(client, "execute_shell", "bad result")
        self.assertIn("Invalid tool result type", compressed)

    def test_tool_result_compression_handles_structured_result(self):
        client = object.__new__(AIClient)

        compressed = AIClient._compress_tool_result(
            client,
            "temporary_auto_validate_geometry",
            {
                "success": True,
                "summary": "临时 Auto 验证完成: /obj/geo1/OUT points=4",
                "result": {"node_path": "/obj/geo1/OUT", "point_count": 4},
            },
        )

        self.assertIn("points=4", compressed)
        self.assertIn("/obj/geo1/OUT", compressed)

    def test_tool_result_compression_preserves_validation_contract_signals(self):
        client = object.__new__(AIClient)
        compressed = AIClient._compress_tool_result(
            client,
            "temporary_auto_validate_geometry",
            {
                "success": True,
                "result": "x" * 1000,
                "health": "unknown",
                "freshness": {"status": "fresh", "cook_succeeded": True},
                "validation_blocked": True,
                "recovery_hint": "retry target validation",
                "restore_attempted": True,
                "restore_succeeded": False,
                "restored_update_mode": "AutoUpdate",
            },
        )

        self.assertIn("health=unknown", compressed)
        self.assertIn("freshness=fresh", compressed)
        self.assertIn("validation_blocked=true", compressed)
        self.assertIn("restore_succeeded=false", compressed)
        self.assertIn("retry target validation", compressed)

    def test_failed_tool_result_compression_preserves_validation_contract_signals(self):
        client = object.__new__(AIClient)
        compressed = AIClient._compress_tool_result(
            client,
            "temporary_auto_validate_geometry",
            {
                "success": False,
                "error": "恢复 Update Mode 失败",
                "health": "unknown",
                "freshness": {"status": "unknown"},
                "restore_attempted": True,
                "restore_succeeded": False,
                "restored_update_mode": "unknown",
            },
        )

        self.assertIn("恢复 Update Mode 失败", compressed)
        self.assertIn("health=unknown", compressed)
        self.assertIn("freshness=unknown", compressed)
        self.assertIn("restore_succeeded=false", compressed)

    def test_unwritable_parameter_compression_preserves_bounded_recovery_fields(self):
        client = object.__new__(AIClient)
        compressed = client._compress_tool_result("set_node_parameter", {
            "success": False, "error": "参数当前不可写", "error_code": "parameter_disabled",
            "data": {"parameter_disabled": True, "parameter_locked": False,
                     "nearest_editable_ancestor": "/obj/FX",
                     "private_value": "do-not-leak"},
        })

        self.assertIn("error_code=parameter_disabled", compressed)
        self.assertIn("parameter_disabled=true", compressed)
        self.assertIn("nearest_editable_ancestor=/obj/FX", compressed)
        self.assertNotIn("private_value", compressed)
        self.assertNotIn("do-not-leak", compressed)

    def test_json_execution_profile_uses_tool_registry(self):
        registry_profile = {
            "async_tools": {"web_search", "custom_async"},
            "batch_readonly_tools": {"inspect_node", "custom_readonly"},
        }
        with mock.patch("houdini_agent.utils.tool_registry.get_tool_registry") as get_registry:
            get_registry.return_value.build_streaming_executor_profile.return_value = registry_profile

            profile = AIClient._build_tool_execution_profile()

        self.assertEqual(profile["async_tools"], {"web_search", "custom_async"})
        self.assertEqual(profile["batch_readonly_tools"], {"inspect_node", "custom_readonly"})
        self.assertIn("history_query_tools", profile)

    def test_json_execution_profile_falls_back_without_registry(self):
        with mock.patch("houdini_agent.utils.tool_registry.get_tool_registry", side_effect=RuntimeError("boom")):
            profile = AIClient._build_tool_execution_profile()

        self.assertIn("web_search", profile["async_tools"])
        self.assertIn("execute_shell", profile["async_tools"])
        self.assertIn("get_node_parameters", profile["batch_readonly_tools"])

    def test_history_query_tools_use_execution_profile(self):
        registry_profile = {
            "history_query_tools": {"inspect_node", "web_search"},
        }
        with mock.patch("houdini_agent.utils.tool_registry.get_tool_registry") as get_registry:
            get_registry.return_value.build_streaming_executor_profile.return_value = registry_profile

            query_tools = AIClient._history_query_tools()

        self.assertEqual(query_tools, {"inspect_node", "web_search"})

    def test_compression_tool_groups_use_execution_profile(self):
        registry_profile = {
            "compression_query_tools": {"inspect_node"},
            "compression_operation_tools": {"create_node"},
        }
        with mock.patch("houdini_agent.utils.tool_registry.get_tool_registry") as get_registry:
            get_registry.return_value.build_streaming_executor_profile.return_value = registry_profile

            query_tools, operation_tools = AIClient._compression_tool_groups()

        self.assertEqual(query_tools, {"inspect_node"})
        self.assertEqual(operation_tools, {"create_node"})

    def test_thinking_tool_groups_use_execution_profile(self):
        registry_profile = {
            "thinking_simple_success_tools": {"inspect_node"},
            "thinking_deep_tools": {"connect_nodes"},
        }
        with mock.patch("houdini_agent.utils.tool_registry.get_tool_registry") as get_registry:
            get_registry.return_value.build_streaming_executor_profile.return_value = registry_profile

            simple_tools, deep_tools = AIClient._thinking_tool_groups()

        self.assertEqual(simple_tools, {"inspect_node"})
        self.assertEqual(deep_tools, {"connect_nodes"})

    def test_loop_guidance_query_tools_use_execution_profile(self):
        registry_profile = {
            "loop_guidance_query_tools": {"get_parameter_schema"},
        }
        with mock.patch("houdini_agent.utils.tool_registry.get_tool_registry") as get_registry:
            get_registry.return_value.build_streaming_executor_profile.return_value = registry_profile

            query_tools = AIClient._loop_guidance_query_tools()

        self.assertEqual(query_tools, {"get_parameter_schema"})

    def test_list_skills_parameter_churn_has_hard_discovery_budget(self):
        reason = AIClient._tool_loop_abort_reason(
            tool_name="list_skills",
            consecutive_same_calls=1,
            window_same_count=1,
            consecutive_same_tool=8,
        )

        self.assertIn("list_skills", reason)
        self.assertIn("run_skill", reason)

    def test_batch_mutation_is_not_stopped_by_discovery_budget(self):
        reason = AIClient._tool_loop_abort_reason(
            tool_name="set_node_parameter",
            consecutive_same_calls=1,
            window_same_count=1,
            consecutive_same_tool=8,
        )

        self.assertIsNone(reason)


class AIClientContextTrimTest(unittest.TestCase):
    @staticmethod
    def _tool_round(label, call_id):
        return [
            {"role": "user", "content": label},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": call_id,
                    "type": "function",
                    "function": {"name": "inspect_node", "arguments": "{}"},
                }],
            },
            {"role": "tool", "tool_call_id": call_id, "content": "result " + ("x" * 400)},
            {"role": "assistant", "content": label + " complete"},
        ]

    def test_progressive_trim_keeps_recent_complete_round_and_tool_pairing(self):
        client = object.__new__(AIClient)
        messages = [{"role": "system", "content": "rules"}]
        messages.extend(self._tool_round("old", "old_call"))
        messages.extend(self._tool_round("middle", "middle_call"))
        messages.extend(self._tool_round("current", "current_call"))

        trimmed = client._progressive_trim(messages, [], trim_level=3, tools=[])

        self.assertEqual(trimmed[0], {"role": "system", "content": "rules"})
        self.assertIn("current", [m.get("content") for m in trimmed if m.get("role") == "user"])
        call_ids = {
            tc["id"]
            for message in trimmed
            for tc in message.get("tool_calls", [])
        }
        tool_ids = {
            message["tool_call_id"]
            for message in trimmed
            if message.get("role") == "tool"
        }
        self.assertEqual(call_ids, tool_ids)

    def test_progressive_trim_counts_tools_in_every_budget_check(self):
        client = object.__new__(AIClient)
        messages = [{"role": "system", "content": "rules"}]
        messages.extend(self._tool_round("old", "old_call"))
        messages.extend(self._tool_round("current", "current_call"))
        tools = [{"type": "function", "function": {"description": "schema"}}]
        seen_tools = []

        def count(actual_messages, actual_tools=None):
            seen_tools.append(actual_tools)
            return len(actual_messages) * 100 + (500 if actual_tools else 0)

        with mock.patch.object(client, "_estimate_messages_tokens", side_effect=count):
            client._progressive_trim(messages, [], trim_level=1, tools=tools)

        self.assertGreater(len(seen_tools), 1)
        self.assertTrue(all(actual_tools is tools for actual_tools in seen_tools))

    def test_agent_loop_http_413_retries_with_tools_aware_progressive_trim(self):
        client = object.__new__(AIClient)
        client._tool_executor = mock.Mock()
        client._stop_event = mock.Mock()
        client._stop_event.is_set.return_value = False
        client._get_streaming_tool_executor = mock.Mock()
        client._get_streaming_tool_executor.return_value.reset.return_value = None
        client._sanitize_working_messages = lambda messages: messages
        client._ensure_context_within_budget = lambda messages, tools, limit: None
        client._progressive_trim = mock.Mock(side_effect=lambda messages, history, **kwargs: [
            {"role": "user", "content": "inspect"}
        ])
        client.chat_stream = mock.Mock(side_effect=[
            iter([{"type": "error", "error": "HTTP 413 payload too large"}]),
            iter([{"type": "content", "content": "done"}, {"type": "done", "usage": {}}]),
        ])
        tools = [{"type": "function", "function": {"name": "inspect_node"}}]
        content_updates = []

        result = client.agent_loop_stream(
            messages=[
                {"role": "user", "content": "old context"},
                {"role": "assistant", "content": "old answer"},
                {"role": "user", "content": "inspect"},
            ],
            model="test-model",
            provider="test-provider",
            tools_override=tools,
            on_content=content_updates.append,
            max_iterations=2,
            context_limit=10000,
        )

        self.assertTrue(result["ok"])
        self.assertEqual(client.chat_stream.call_count, 2)
        self.assertIs(client._progressive_trim.call_args.kwargs["tools"], tools)
        self.assertEqual(client._progressive_trim.call_args.kwargs["trim_level"], 1)
        self.assertTrue(any("请求体过大" in update for update in content_updates))
        self.assertFalse(any("上下文超限" in update for update in content_updates))

    def test_new_messages_survive_initial_history_trim(self):
        client = AIClientThinkingHintTest._loop_client([
            [{"type": "error", "error": "context_length_exceeded"}],
            [AIClientThinkingHintTest._tool_call_chunk("fresh-call"),
             {"type": "done", "usage": {}}],
            [{"type": "content", "content": "Fresh answer."}, {"type": "done", "usage": {}}],
        ])
        client._progressive_trim = mock.Mock(return_value=[
            {"role": "user", "content": "current request"},
        ])

        result = client.agent_loop_stream(
            messages=[
                {"role": "user", "content": "old request"},
                {"role": "assistant", "content": "old answer"},
                {"role": "user", "content": "current request"},
            ],
            model="test-model",
            provider="test-provider",
            tools_override=[],
            max_iterations=3,
        )

        assistant_calls = [
            message for message in result["new_messages"]
            if message.get("role") == "assistant" and message.get("tool_calls")
        ]
        tool_results = [
            message for message in result["new_messages"]
            if message.get("tool_call_id") == "fresh-call"
        ]
        self.assertEqual(len(assistant_calls), 1)
        self.assertEqual(len(tool_results), 1)
        self.assertEqual(result["final_content"].strip(), "Fresh answer.")

    def test_request_body_budget_removes_old_images_before_current_image(self):
        old_image = "data:image/png;base64," + ("A" * 2500)
        current_image = "data:image/png;base64," + ("B" * 2500)
        messages = [
            {"role": "user", "content": [
                {"type": "text", "text": "old"},
                {"type": "image_url", "image_url": {"url": old_image}},
            ]},
            {"role": "assistant", "content": "answer"},
            {"role": "user", "content": [
                {"type": "text", "text": "current"},
                {"type": "image_url", "image_url": {"url": current_image}},
            ]},
        ]

        result, removed = AIClient._fit_messages_to_request_body_budget(
            messages, tools=[], max_body_bytes=3500
        )

        self.assertEqual(removed, 1)
        self.assertIsInstance(result[0]["content"], str)
        self.assertEqual(result[-1]["content"][1]["image_url"]["url"], current_image)

    def test_request_body_budget_fails_closed_when_current_image_cannot_fit(self):
        messages = [{"role": "user", "content": [
            {"type": "text", "text": "current"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + ("A" * 5000)}},
        ]}]

        with self.assertRaisesRegex(ValueError, "请求体仍超过"):
            AIClient._fit_messages_to_request_body_budget(
                messages, tools=[], max_body_bytes=1000
            )

    def test_agent_loop_http_413_aborts_when_request_body_did_not_shrink(self):
        client = object.__new__(AIClient)
        client._tool_executor = mock.Mock()
        client._stop_event = mock.Mock()
        client._stop_event.is_set.return_value = False
        client._get_streaming_tool_executor = mock.Mock()
        client._get_streaming_tool_executor.return_value.reset.return_value = None
        client._sanitize_working_messages = lambda messages: messages
        client._ensure_context_within_budget = lambda messages, tools, limit: None
        client._progressive_trim = mock.Mock(side_effect=lambda messages, history, **kwargs: list(messages))
        client.chat_stream = mock.Mock(return_value=iter([
            {"type": "error", "error": "HTTP 413 Request Entity Too Large"},
        ]))

        result = client.agent_loop_stream(
            messages=[{"role": "user", "content": "inspect"}],
            model="test-model",
            provider="test-provider",
            tools_override=[],
            max_iterations=4,
        )

        self.assertFalse(result["ok"])
        self.assertEqual(client.chat_stream.call_count, 1)
        self.assertIn("请求体过大", result["error"])

    def test_json_mode_http_413_aborts_without_context_overflow_message(self):
        client = object.__new__(AIClient)
        client._tool_executor = mock.Mock()
        client._stop_event = mock.Mock()
        client._stop_event.is_set.return_value = False
        client._sanitize_working_messages = lambda messages: messages
        client._ensure_context_within_budget = lambda messages, tools, limit: None
        client._progressive_trim = mock.Mock(side_effect=lambda messages, history, **kwargs: list(messages))
        client.chat_stream = mock.Mock(return_value=iter([
            {"type": "error", "error": "HTTP 413 Request Entity Too Large"},
        ]))
        content_updates = []

        result = client.agent_loop_json_mode(
            messages=[{"role": "user", "content": "inspect"}],
            model="test-model",
            provider="test-provider",
            tools_override=[],
            on_content=content_updates.append,
            max_iterations=4,
        )

        self.assertFalse(result["ok"])
        self.assertEqual(client.chat_stream.call_count, 1)
        self.assertIn("请求体过大", result["error"])
        self.assertFalse(any("上下文超限" in update for update in content_updates))


if __name__ == "__main__":
    unittest.main()
