# -*- coding: utf-8 -*-

import unittest
import copy
import json
import threading
from unittest import mock

from houdini_agent.core.agent_request_assembly import (
    build_context,
    finalize_context_request,
    finalize_tools,
    has_prior_completed_turn,
    normalize_history,
    normalize_provider_messages,
    prepare_history_for_request,
)
from houdini_agent.utils.token_optimizer import DynamicContextSection


def _image(text, url):
    return [
        {'type': 'text', 'text': text},
        {'type': 'image_url', 'image_url': {'url': url}},
    ]


class AgentRequestAssemblyTest(unittest.TestCase):
    def test_execute_prepared_request_without_host(self):
        from houdini_agent.core.agent_execution import execute_agent_request, ExecutionEvents
        from houdini_agent.core.agent_request_assembly import AgentRequest

        for mode, has_tools, native, expected_limit in (
                ('ask', False, False, None), ('ask', True, True, 15),
                ('plan_planning', False, True, 20), ('plan_executing', True, False, 37),
                ('agent', False, True, 37), ('agent', True, False, 37)):
            with self.subTest(mode=mode, has_tools=has_tools, native=native):
                client = mock.Mock()
                client.is_stop_requested.return_value = False
                client._supports_function_calling.return_value = native
                client.chat_stream.return_value = iter([
                    {'type': 'thinking', 'content': 'thinking'}, {'type': 'content', 'content': 'answer'},
                    {'type': 'done', 'usage': {'total_tokens': 9}},
                ])
                sink = mock.Mock()
                events = ExecutionEvents(sink.generating, sink.content, sink.thinking, sink.tool_call,
                                         sink.tool_result, sink.delta, sink.iteration, sink.compacted)
                request = AgentRequest([{'role': 'user', 'content': 'read'}],
                                       [{'function': {'name': 'read'}}] if has_tools else [], mock.Mock())
                result = execute_agent_request(client, request, mode=mode, model='m', provider='p',
                    enable_thinking=True, supports_vision=False, context_limit=4096, events=events,
                    tool_exposure=sink.exposure, run_limits={'max_iterations': 37, 'max_tool_calls': 17},
                    plan_resume=sink.resume, initial_actual_tokens=100, state_context='keep',
                    reasoning_effort='high')
                target = client.chat_stream if expected_limit is None else client.agent_loop_auto
                self.assertEqual(target.call_args.kwargs['reasoning_effort'], 'high')
                if expected_limit is None:
                    self.assertEqual(result['content'], 'answer')
                    self.assertEqual(result['usage'], {'total_tokens': 9})
                    self.assertEqual(sink.mock_calls, [mock.call.generating(), mock.call.thinking('thinking'),
                                                       mock.call.content('answer')])
                    client.agent_loop_auto.assert_not_called()
                    continue
                self.assertIs(result, client.agent_loop_auto.return_value)
                args = client.agent_loop_auto.call_args.kwargs
                self.assertIs(args['messages'], request.messages)
                self.assertIs(args['tools_override'], request.tools)
                self.assertIs(args['tool_exposure'], sink.exposure)
                self.assertEqual(args['max_iterations'], expected_limit)
                self.assertEqual(args.get('max_tool_calls'), 17 if expected_limit == 37 else None)
                self.assertEqual('on_tool_args_delta' in args, mode != 'ask')
                self.assertIs(args.get('on_plan_incomplete'), sink.resume if mode == 'plan_executing' else None)
                if mode == 'agent':
                    self.assertTrue(args['on_incomplete']())
                    self.assertIsNone(args['on_incomplete']())
                else:
                    self.assertNotIn('on_incomplete', args)

    def test_chat_stream_serializes_tool_protocol_into_http_payload(self):
        requests_stub = mock.Mock()
        requests_stub.exceptions.Timeout = TimeoutError
        requests_stub.exceptions.RequestException = Exception
        with mock.patch.dict('sys.modules', {'requests': requests_stub}):
            from houdini_agent.utils.ai_client import AIClient

        captured_payloads = []

        class FakeResponse(object):
            status_code = 200
            encoding = 'utf-8'

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                return False

            def iter_content(self, chunk_size=None, decode_unicode=False):
                yield b'data: [DONE]\n\n'

        class FakeSession(object):
            def post(self, url, **kwargs):
                captured_payloads.append(copy.deepcopy(kwargs['json']))
                return FakeResponse()

        reference = 'res_' + 'b' * 32
        messages = [
            {'role': 'user', 'content': 'inspect'},
            {'role': 'assistant', 'content': None, 'tool_calls': [{
                'id': 'call_1', 'type': 'function',
                'function': {'name': 'get_scene_snapshot', 'arguments': '{}'},
            }]},
            {'role': 'tool', 'tool_call_id': 'call_1', 'content': json.dumps({
                'success': True, 'result_ref': reference, 'next_offset': 600,
            })},
        ]
        client = object.__new__(AIClient)
        client._http_session = FakeSession()
        client._stop_event = threading.Event()
        client._max_retries = 1
        client._chunk_timeout = 30
        client._get_api_key = mock.Mock(return_value='')
        client._get_api_url = mock.Mock(return_value='http://example.invalid/chat')
        client._is_anthropic_protocol = mock.Mock(return_value=False)

        events = list(client.chat_stream(
            messages=messages,
            model='test-model',
            provider='custom',
            tools=[],
        ))

        self.assertEqual(events[-1]['type'], 'done')
        outgoing = captured_payloads[0]['messages']
        self.assertEqual(outgoing[1]['tool_calls'][0]['id'], 'call_1')
        self.assertEqual(outgoing[2]['tool_call_id'], 'call_1')
        self.assertEqual(json.loads(outgoing[2]['content'])['result_ref'], reference)

    def test_natural_language_discovery_ranks_names_and_intent(self):
        from houdini_agent.core.agent_request_assembly import ToolExposureState
        from houdini_agent.utils.tool_registry import ToolRegistry

        registry = ToolRegistry()
        schemas = [{"type": "function", "function": {"name": name, "description": description, "parameters": {}}}
                   for name, description in (
                       ("search_tool_contracts", "search tools"),
                       ("get_usd_prim_info", "Inspect USD prim details"),
                       ("get_usd_layer_stack", "Inspect USD layers"),
                   )]
        registry.register_core_tools(schemas)
        exposure = ToolExposureState(registry, schemas[:1])

        result = exposure.load("USD prim details", limit=1)

        self.assertTrue(result["success"])
        self.assertEqual(result["result"]["matches"][0]["name"], "get_usd_prim_info")
        chinese = exposure.load("查看 USD 场景", limit=2)
        self.assertTrue(chinese["success"])

    def test_initial_tool_budget_falls_back_and_keeps_discovery_usable(self):
        from houdini_agent.core.agent_request_assembly import ToolExposureState
        from houdini_agent.utils.tool_registry import ToolRegistry

        registry = ToolRegistry()
        schemas = [{"type": "function", "function": {
            "name": name, "description": description, "parameters": {},
        }} for name, description in (
            ("search_tool_contracts", "search"), ("get_usd_prim_info", "prim"),
            ("get_usd_layer_stack", "large " * 3000),
        )]
        registry.register_core_tools(schemas)
        events = []
        exposure = ToolExposureState(registry, schemas, max_schema_tokens=200, record_event=events.append)

        self.assertEqual(exposure.exposed_names(), {"search_tool_contracts"})
        self.assertEqual(events[0]["retained_tools"], ["search_tool_contracts"])
        self.assertGreater(events[0]["initial_schema_tokens"], events[0]["max_schema_tokens"])
        self.assertLessEqual(events[0]["schema_tokens"], 200)
        self.assertTrue(exposure.load("get_usd_prim_info", limit=1)["success"])
        self.assertEqual(exposure.load("get_usd_layer_stack", limit=1)["error_code"], "tool_schema_budget")
        with self.assertRaisesRegex(ValueError, "minimum.*budget"):
            ToolExposureState(registry, schemas, max_schema_tokens=1)

    def test_reclaim_only_optional_schemas_and_keep_successful_loads_atomic(self):
        from unittest.mock import Mock
        from houdini_agent.core.agent_request_assembly import ToolExposureState
        from houdini_agent.core.streaming_tool_executor import StreamingToolExecutor
        from houdini_agent.utils.token_optimizer import TokenOptimizer
        from houdini_agent.utils.tool_registry import ToolRegistry

        registry = ToolRegistry()
        base = ["search_tool_contracts", "update_plan_step", "inspect_node"]
        group = sorted(registry._expand_tool_dependencies({"create_node"}))
        required = base + ["get_node_connections"] + group
        optional = "get_usd_prim_info"
        schemas = [dict(type="function", function=dict(name=name, parameters={}, description="word"))
                   for name in required + [optional, "save_hip", "get_scene_snapshot"]]
        registry.register_core_tools(schemas)
        count = TokenOptimizer().calculate_message_tokens
        cap = count([], tools=schemas[:len(required)])
        events = []
        initial = registry.get_tool_schemas(base + [optional])
        exposure = ToolExposureState(registry, initial, mode="plan_executing",
                                     required_tools=["inspect_node"], max_schema_tokens=cap,
                                     record_event=events.append)
        self.assertTrue(exposure.load("get_node_connections", limit=1)["success"])
        result = exposure.load("create_node", limit=1)["result"]
        self.assertEqual(result["evicted_tools"], [optional])
        self.assertEqual(events[-1]["evicted_tools"], result["evicted_tools"])
        self.assertEqual(exposure.exposed_names(), set(required))
        self.assertEqual(result["schema_tokens"], count([], tools=exposure.snapshot()))
        before = exposure.snapshot()
        denied = exposure.load("save_hip", limit=1)
        self.assertEqual(denied["error_code"], "tool_schema_budget")
        self.assertGreater(denied["required_schema_tokens"], cap)
        self.assertEqual(exposure.snapshot(), before)
        dispatch = Mock()
        rejected = StreamingToolExecutor(dispatch, None, None).execute_round(
            [("over", "save_hip", {}, {})], tool_exposure=exposure, exposed_names=exposure.exposed_names())
        self.assertEqual(rejected["results_ordered"][0]["error_code"], "tool_not_exposed")
        dispatch.assert_not_called()
        registry.set_enabled("get_scene_snapshot", False)
        self.assertFalse(exposure.load("save_hip", limit=1)["success"])
        self.assertEqual(exposure.snapshot(), before)
        exposure.pause_writes()
        self.assertFalse(exposure.load("create_node", limit=1)["success"])
        self.assertNotIn("create_node", exposure.exposed_names())

    def test_initial_tool_budget_preserves_mode_and_discovery_permissions(self):
        from houdini_agent.core.agent_request_assembly import ToolExposureState
        from houdini_agent.utils.tool_registry import ToolRegistry

        registry = ToolRegistry()
        schemas = [{"type": "function", "function": {
            "name": name, "description": "large " * 3000 if name == "get_network_structure" else name,
            "parameters": {},
        }} for name in ("search_tool_contracts", "create_plan", "ask_question", "update_plan_step", "get_network_structure")]
        registry.register_core_tools(schemas)
        for mode, plan_tools in (("plan_planning", {"ask_question", "create_plan"}),
                                 ("plan_executing", {"update_plan_step"})):
            with self.subTest(mode=mode):
                exposure = ToolExposureState(registry, schemas, mode=mode, max_schema_tokens=500)
                self.assertEqual(exposure.exposed_names(), plan_tools | {"search_tool_contracts"})

        registry.set_enabled("search_tool_contracts", False)
        with self.assertRaisesRegex(ValueError, "discovery is unavailable"):
            ToolExposureState(registry, schemas, max_schema_tokens=500)

    def test_capture_permission_is_an_upper_bound_on_initial_and_repeated_loads(self):
        from houdini_agent.core.agent_request_assembly import ToolExposureState
        from houdini_agent.core.visual_acceptance import CAPTURE_TOOLS, capture_permission_for_request
        from houdini_agent.utils.tool_registry import ToolRegistry

        reg = ToolRegistry()
        schemas = [{'type': 'function', 'function': {'name': n, 'description': n, 'parameters': {}}}
                   for n in sorted(CAPTURE_TOOLS | {'inspect_node'})]
        reg.register_core_tools(schemas)
        graph, view = {'capture_network'}, {'capture_viewport'}
        cases = [
            ('禁止自动截取视口画面', True, set()),
            ('请截图，但禁止自动截取视口画面', False, set()),
            ('截图功能怎么用？', False, set()),
            ('请截图，只截节点图', False, graph),
            ('请截图，只截节点图', True, graph),
            ('先调整镜头，请截图，只截节点图', True, graph),
            ('请截图，只截镜头', False, view),
            ('请截图，只截镜头', True, view),
            ('看看节点图', False, graph),
        ]
        for mode in ('agent', 'plan_executing', 'ask', 'plan_planning'):
            automatic = mode in ('agent', 'plan_executing')
            for message, setting, expected in cases + [('整理节点', True, CAPTURE_TOOLS if automatic else set())]:
                with self.subTest(mode=mode, message=message, setting=setting):
                    scope = capture_permission_for_request(setting, message, mode)
                    self.assertEqual(scope.allowed_tools, expected)
                    self.assertEqual(scope.auto_gate, bool(setting and automatic and expected))
                    for initial in ([], schemas):
                        exposure = ToolExposureState(reg, initial, mode=mode, capture_permission=scope)
                        self.assertEqual(exposure.exposed_names() & CAPTURE_TOOLS, expected if initial else set())
                        for _ in range(2):
                            for name in sorted(CAPTURE_TOOLS):
                                self.assertEqual(exposure.load(name, limit=1)['success'], name in expected)
                        self.assertEqual({t['function']['name'] for t in exposure.snapshot()} & CAPTURE_TOOLS, expected)

    def test_tool_discovery_budget_failure_does_not_partially_load_tools(self):
        from houdini_agent.core.agent_request_assembly import ToolExposureState
        from houdini_agent.utils.tool_registry import ToolRegistry

        registry = ToolRegistry()
        small = {"type": "function", "function": {"name": "search_tool_contracts", "description": "search", "parameters": {}}}
        large = {"type": "function", "function": {"name": "get_usd_prim_info", "description": "large " * 3000, "parameters": {}}}
        registry.register_core_tools([small, large])
        exposure = ToolExposureState(registry, [small], max_schema_tokens=200)
        before = exposure.snapshot()

        result = exposure.load("get_usd_prim_info")

        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "tool_schema_budget")
        self.assertEqual(exposure.snapshot(), before)

    def test_repeated_description_is_only_omitted_from_a_tight_current_packet(self):
        from houdini_agent.core.agent_request_assembly import ToolExposureState
        from houdini_agent.utils.ai_client import AIClient
        from houdini_agent.utils.tool_registry import ToolRegistry

        registry = ToolRegistry()
        name = "get_usd_prim_info"
        schemas = [dict(type="function", function=dict(name=n, description="read details", parameters={}))
                   for n in ("search_tool_contracts", name)]
        registry.register_core_tools(schemas)
        exposure = ToolExposureState(registry, schemas[:1], mode="ask")
        receipt = exposure.load(name, limit=1)["result"]
        content = json.dumps(receipt, ensure_ascii=False) + "\n\nCheck the result."
        message = dict(role="tool", tool_call_id="discovery", content=content)
        fn = dict(name="search_tool_contracts", arguments=json.dumps(dict(query=name, load=True)))
        messages = [dict(role="user", content="inspect only"),
                    dict(role="assistant", tool_calls=[dict(id="discovery", type="function", function=fn)]),
                    message]
        originals = copy.deepcopy(messages)
        trusted = {"discovery": message}
        tools = exposure.snapshot()
        client = object.__new__(AIClient)
        count = client._estimate_messages_tokens
        compact = exposure.compact_discoveries(messages, tools, trusted)
        required = count(compact, tools)
        full = count(messages, tools)
        self.assertLess(required, full)
        self.assertNotIn("description", compact[-1]["content"])
        self.assertTrue(compact[-1]["content"].endswith("Check the result."))

        def fit(limit):
            return client._fit_followup(messages, tools, limit, exposure, [receipt], discoveries=trusted)

        self.assertEqual(fit(full), (tools, originals))
        self.assertEqual(fit(required), (tools, compact))
        tight = exposure.compact_discoveries(messages, tools, trusted, include_previews=True)
        minimum = count(tight, tools)
        self.assertLess(minimum, required)
        self.assertEqual(fit(minimum), (tools, tight))
        self.assertEqual(json.loads(tight[-1]["content"].splitlines()[0]),
                         json.loads(compact[-1]["content"].splitlines()[0]))
        self.assertTrue(tight[-1]["content"].endswith("\n\nCheck the result."))
        with self.assertRaises(RuntimeError):
            fit(minimum - 1)
        self.assertEqual(fit(full), (tools, originals))
        self.assertEqual(messages, originals)
        other = ToolExposureState(registry, schemas, mode="ask")
        self.assertEqual(other.compact_discoveries(messages, tools, trusted), originals)
        self.assertEqual(exposure.compact_discoveries(messages, tools, {}), originals)
        changed = copy.deepcopy(tools)
        next(t for t in changed if t["function"]["name"] == name)["function"]["description"] += "!"
        for offered in ([], changed, tools + changed):
            self.assertEqual(exposure.compact_discoveries(messages, offered, trusted), originals)
        # An identical string parsed from history, or a modified result, is not a live receipt.
        for value in (content.encode().decode(), content.replace("read details", "read"), "invalid JSON"):
            fake = dict(message, content=value)
            self.assertEqual(exposure.compact_discoveries([fake], tools, trusted), [fake])
        registry.set_enabled(name, False)
        current = exposure.snapshot()
        self.assertEqual(exposure.compact_discoveries(messages, current, trusted), originals)

    def test_tight_discovery_accepts_only_the_canonical_preview_of_a_live_definition(self):
        from houdini_agent.core.agent_request_assembly import ToolExposureState
        from houdini_agent.utils.ai_client import AIClient
        from houdini_agent.utils.tool_registry import get_tool_registry

        registry = get_tool_registry()
        initial = registry.get_tool_schemas(["search_tool_contracts"])
        exposure = ToolExposureState(registry, initial)
        name = "create_nodes_batch"
        receipt = exposure.load(name, limit=1)["result"]
        preview = receipt["matches"][0]["description"]
        self.assertEqual(len(preview), 200)
        content = json.dumps(receipt, ensure_ascii=False) + "\nCheck the result."
        msg = dict(role="tool", tool_call_id="discover", content=content)
        trusted = {"discover": msg}
        messages, tools = [msg], exposure.snapshot()
        original = copy.deepcopy((messages, tools))
        client = object.__new__(AIClient)
        full = client._estimate_messages_tokens(messages, tools)
        compact = exposure.compact_discoveries(messages, tools, trusted, include_previews=True)
        cost = client._estimate_messages_tokens(compact, tools)
        self.assertLess(cost, full)
        self.assertEqual(exposure.compact_discoveries(messages, tools, trusted), messages)
        expected = copy.deepcopy(receipt)
        del expected["matches"][0]["description"]
        encoded = json.dumps(expected, ensure_ascii=False, separators=(",", ":"))
        self.assertEqual(compact, [dict(msg, content=encoded + "\nCheck the result.")])
        for limit, view in ((full, messages), (cost, compact), (full, messages)):
            self.assertEqual(client._fit_followup(messages, tools, limit, exposure, [receipt], discoveries=trusted),
                             (tools, view))
        with self.assertRaises(RuntimeError):
            client._fit_followup(messages, tools, cost - 1, exposure, [receipt], discoveries=trusted)
        self.assertEqual((messages, tools), original)
        changed = copy.deepcopy(tools)
        fn = next(t["function"] for t in changed if t["function"]["name"] == name)
        self.assertTrue(fn["description"].startswith(preview))
        fn["description"] += " altered suffix"
        for offered in (initial, changed, tools + tools):
            self.assertEqual(exposure.compact_discoveries(messages, offered, trusted, include_previews=True), messages)
        for value in (content.encode().decode(), content.replace(preview[:10], "shorter")):
            other = dict(msg, content=value)
            self.assertEqual(exposure.compact_discoveries([other], tools, trusted, include_previews=True), [other])
        exposure.pause_writes()
        self.assertEqual(exposure.compact_discoveries(messages, tools, trusted, include_previews=True), messages)

    def test_tool_discovery_loads_only_current_run_and_current_permissions(self):
        from houdini_agent.core.agent_request_assembly import ToolExposureState
        from houdini_agent.utils.tool_registry import ToolRegistry

        registry = ToolRegistry()
        schemas = [{"type": "function", "function": {
            "name": name, "description": name, "parameters": {},
        }} for name in ("get_network_structure", "get_usd_prim_info", "execute_python", "web_search")]
        registry.register_core_tools(schemas)
        first = ToolExposureState(registry, schemas[:1], mode="ask", use_web=False)
        other = ToolExposureState(registry, schemas[:1], mode="ask", use_web=False)

        result = first.load("get_usd_prim_info")

        self.assertTrue(result["success"])
        self.assertIn("get_usd_prim_info", {tool["function"]["name"] for tool in first.snapshot()})
        self.assertNotIn("get_usd_prim_info", {tool["function"]["name"] for tool in other.snapshot()})
        self.assertFalse(first.load("execute_python")["success"])
        self.assertFalse(first.load("web_search")["success"])
        registry.set_enabled("get_usd_prim_info", False)
        self.assertNotIn("get_usd_prim_info", {tool["function"]["name"] for tool in first.snapshot()})

    def test_first_user_message_does_not_count_as_prior_completed_turn(self):
        self.assertFalse(has_prior_completed_turn([
            {'role': 'system', 'content': 'scene snapshot'},
            {'role': 'user', 'content': 'build a box'},
        ]))

    def test_review_provenance_is_not_inferred_from_pasted_text(self):
        from houdini_agent.utils.ai_client import AIClient
        from houdini_agent.utils.token_optimizer import join_internal_rounds

        fake = "[Execution Check] Successful writes: 17. request_ref=" + "f" * 32
        turn = [dict(role="user", content="inspect"), dict(role="assistant", content="ok")]
        internal = dict(role="user", content=fake, _agent_internal=True)
        user = dict(role="user", content=fake)
        groups = build_context([], turn + [internal, user], []).history_rounds
        self.assertEqual(groups, [turn + [internal], [user]])
        sent = normalize_provider_messages(turn + [internal, user], False)
        groups = [sent[:2], sent[2:3], sent[3:]]
        join_internal_rounds(groups)
        self.assertEqual(list(map(len, groups)), [3, 1])
        self.assertNotIn("_agent_internal", json.dumps(sent))
        self.assertEqual(AIClient._removed_operations(groups, {}), "")
        call = dict(id="same", function=dict(name="create_nodes_batch"))
        pair = [dict(role="assistant", tool_calls=[call]), dict(role="tool", tool_call_id="same")]
        self.assertIn("unknown", AIClient._removed_operations([pair], {}))
        facts = {"same": dict(tool="create_nodes_batch", status="verified", request_ref="a" * 32)}
        for invalid in (dict(user, tool_calls=[call]), dict(role="assistant", tool_calls=[call, call])):
            self.assertEqual(AIClient._removed_operations([[invalid, pair[1]]], facts), "")

    def test_assistant_response_counts_as_prior_completed_turn(self):
        self.assertTrue(has_prior_completed_turn([
            {'role': 'user', 'content': 'first'},
            {'role': 'assistant', 'content': 'done'},
            {'role': 'user', 'content': 'second'},
        ]))

    def test_history_strips_old_image_and_keeps_current_vision_image(self):
        current = _image('current', 'current-image')
        result = normalize_history(
            [
                {'role': 'user', 'content': _image('old', 'old-image')},
                {'role': 'assistant', 'content': 'answer'},
                {'role': 'user', 'content': current},
            ],
            supports_vision=True,
            fix_alternation=lambda messages: messages,
            tool_result_text=lambda name, content: '%s: %s' % (name, content),
            image_placeholder='image removed',
        )
        self.assertEqual(result[0]['content'], 'old')
        self.assertIs(result[-1]['content'], current)

    def test_history_converts_malformed_legacy_tool_result(self):
        result = normalize_history(
            [{'role': 'tool', 'name': 'legacy', 'content': 'x' * 600}],
            supports_vision=False,
            fix_alternation=lambda messages: messages,
            tool_result_text=lambda name, content: '%s=%s' % (name, content),
            image_placeholder='image removed',
        )
        self.assertEqual(result[0]['role'], 'assistant')
        self.assertTrue(result[0]['content'].startswith('legacy='))
        self.assertEqual(len(result[0]['content']), len('legacy=' ) + 500)

    def test_request_history_compacts_old_tool_results_without_mutating_history(self):
        history = []
        for index in range(4):
            history.extend([
                {'role': 'user', 'content': 'request %d' % index},
                {'role': 'assistant', 'content': None, 'tool_calls': [{
                    'id': 'call_%d' % index,
                    'function': {'name': 'inspect_node', 'arguments': '{}'},
                }]},
                {'role': 'tool', 'tool_call_id': 'call_%d' % index, 'content': str(index) * 250},
            ])

        result = prepare_history_for_request(
            history,
            supports_vision=False,
            fix_alternation=lambda messages: messages,
            tool_result_text=lambda name, content: '%s=%s' % (name, content),
            image_placeholder='image removed',
            summarize_tool_content=lambda content, limit: content[:limit] + '...[summary]',
            protect_recent_rounds=3,
        )

        tool_results = [message['content'] for message in result if message['role'] == 'tool']
        self.assertTrue(tool_results[0].endswith('...[summary]'))
        self.assertEqual(tool_results[1:], [str(index) * 250 for index in range(1, 4)])
        self.assertEqual(history[2]['content'], '0' * 250)

    def test_old_tool_protocol_and_unknown_validation_survive_request_assembly(self):
        with mock.patch.dict('sys.modules', {'requests': mock.Mock()}):
            from houdini_agent.utils.ai_client import AIClient

        client = object.__new__(AIClient)
        reference = 'res_' + 'a' * 32
        payloads = [
            ('get_scene_snapshot', {
                'success': False, 'stored': True, 'result_ref': reference,
                'size': 20000, 'result': 'Large tool result archived. ' * 20,
            }),
            ('read_tool_result', {
                'success': True, 'result_ref': reference, 'pointer': '/result/nodes',
                'offset': 0, 'next_offset': 600, 'total_chars': 1200,
                'content': 'cached geometry /obj/geo1/OUT ' * 30,
            }),
            ('temporary_auto_validate_geometry', {
                'success': False, 'error': 'restore failed /obj/geo1/OUT ' * 30,
                'health': 'unknown', 'freshness': {'status': 'stale'},
                'validation_blocked': True, 'restore_succeeded': False,
            }),
            ('set_node_parameter', {
                'success': True, 'result': '/obj/test/box ' * 40 + '\nWarning: current frame only',
                'verification': {'node_path': '/obj/test/box', 'actual_value': 2.5},
                '_undo_snapshot': {'old_value': 'private snapshot'},
            }),
        ]
        history = []
        for index, (tool_name, payload) in enumerate(payloads):
            history.extend([
                {'role': 'user', 'content': 'request %d' % index},
                {'role': 'assistant', 'content': None, 'tool_calls': [{
                    'id': 'protocol_%d' % index,
                    'function': {'name': tool_name, 'arguments': '{}'},
                }]},
                {'role': 'tool', 'tool_call_id': 'protocol_%d' % index,
                 'content': AIClient._compress_tool_result(client, tool_name, payload)},
            ])

        prepared = prepare_history_for_request(
            history, supports_vision=False,
            fix_alternation=lambda messages: messages,
            tool_result_text=lambda name, content: '%s=%s' % (name, content),
            image_placeholder='image removed',
            summarize_tool_content=AIClient._summarize_tool_content,
            protect_recent_rounds=0,
        )
        outgoing = normalize_provider_messages(prepared, is_reasoning_model=False)
        results = [message for message in outgoing if message['role'] == 'tool']
        archived = json.loads(results[0]['content'])
        self.assertEqual(archived['result_ref'], reference)
        self.assertFalse(archived['success'])
        page = json.loads(results[1]['content'])
        self.assertEqual(page['result_ref'], reference)
        self.assertEqual(page['pointer'], '/result/nodes')
        self.assertEqual(page['offset'], 0)
        self.assertEqual(page['next_offset'], 600)
        self.assertTrue(page['content_omitted'])
        self.assertNotIn('content', page)
        self.assertLess(len(results[1]['content']), len(history[5]['content']))
        repeated_page = json.loads(AIClient._summarize_tool_content(results[1]['content']))
        self.assertEqual(repeated_page, page)
        self.assertIn('health=unknown', results[2]['content'])
        self.assertIn('freshness=stale', results[2]['content'])
        self.assertIn('validation_blocked=true', results[2]['content'])
        self.assertIn('restore_succeeded=false', results[2]['content'])
        self.assertIn('/obj/test/box', results[3]['content'])
        self.assertIn('actual_value=2.5', results[3]['content'])
        self.assertIn('Warning: current frame only', results[3]['content'])
        self.assertNotIn('private snapshot', results[3]['content'])
        self.assertEqual([message['tool_call_id'] for message in results],
                 ['protocol_0', 'protocol_1', 'protocol_2', 'protocol_3'])

    def test_reasoning_assistant_normalization_preserves_tool_call_none(self):
        result = normalize_provider_messages([{
            'role': 'assistant',
            'content': '<think>private</think>',
            'tool_calls': [{'id': 'call_1'}],
            'ignored': 'internal',
        }], is_reasoning_model=True)
        self.assertEqual(result, [{
            'role': 'assistant',
            'content': None,
            'reasoning_content': '',
            'tool_calls': [{'id': 'call_1'}],
        }])

    def test_capture_viewport_degrades_without_mutating_registry_schema(self):
        viewport = {
            'type': 'function',
            'function': {'name': 'capture_viewport', 'description': 'original'},
        }
        tools = finalize_tools([], [viewport], supports_vision=False)
        self.assertEqual(viewport['function']['description'], 'original')
        self.assertIn('必须指定 output_path', tools[0]['function']['description'])

    def test_visual_review_is_removed_for_non_vision_models(self):
        visual_review = {
            'type': 'function',
            'function': {'name': 'visual_review', 'description': 'review'},
        }
        tools = finalize_tools([], [visual_review], supports_vision=False)
        self.assertEqual(tools, [])

    def test_request_vision_directive_matches_exposure_and_budget(self):
        from houdini_agent.core.agent_request_assembly import ToolExposureState
        from houdini_agent.utils.tool_registry import ToolRegistry

        registry = ToolRegistry()
        registry.register_core_tools([
            {'type': 'function', 'function': {
                'name': name, 'description': name, 'parameters': {},
            }} for name in ('create_node', 'visual_review', 'capture_viewport', 'verify_network')
        ])
        prefix = [{'role': 'system', 'content': 'shared cached rules'}]
        assembly = build_context(prefix, [{'role': 'user', 'content': 'create a box'}], [])
        counted_messages = []

        def count_tokens(messages, tools):
            counted_messages.append(copy.deepcopy(messages))
            return sum(len(str(message.get('content', ''))) for message in messages) + len(tools)

        for supports_vision in (True, False, True):
            with self.subTest(supports_vision=supports_vision):
                exposure = ToolExposureState(
                    registry, registry.select_tools_for_request('create a box'),
                    supports_vision=supports_vision,
                )
                counted_messages.clear()
                request = finalize_context_request(
                    assembly, exposure.snapshot(), [], supports_vision, False,
                    10000, count_tokens, None,
                )
                directives = [message['content'] for message in request.messages
                              if message['role'] == 'system'
                              and message['content'].startswith('Current Model Vision Capability:')]
                self.assertEqual(len(directives), 1)
                self.assertEqual(directives[0], 'Current Model Vision Capability: supports_vision=%s.'
                                 % str(supports_vision).lower())
                self.assertEqual('visual_review' in {tool['function']['name'] for tool in request.tools},
                                 supports_vision)
                self.assertTrue(request.budget_result.within_budget)
                self.assertTrue(any(message.get('content') == directives[0]
                                    for message in counted_messages[0]))
                self.assertEqual(request.budget_result.final_tokens,
                                 count_tokens(request.messages, request.tools))
        self.assertEqual(prefix, [{'role': 'system', 'content': 'shared cached rules'}])

    def test_selected_tools_are_not_expanded_without_registry_supplements(self):
        selected = {
            'type': 'function',
            'function': {'name': 'create_node', 'description': 'create'},
        }
        tools = finalize_tools([selected], [], supports_vision=True)
        self.assertEqual(tools, [selected])

    def test_registry_supplement_is_added_without_duplicates(self):
        selected = {
            'type': 'function',
            'function': {'name': 'create_node', 'description': 'create'},
        }
        plugin = {
            'type': 'function',
            'function': {'name': 'plugin_tool', 'description': 'plugin'},
        }
        tools = finalize_tools([selected], [selected, plugin], supports_vision=True)
        self.assertEqual(
            [tool['function']['name'] for tool in tools],
            ['create_node', 'plugin_tool'],
        )

    def test_dynamic_context_budget_matches_rendered_request(self):
        def count_tokens(messages, tools):
            return sum(8 + len(message.get('content') or '') for message in messages) + len(tools)

        def assemble(section_count, target):
            assembly = build_context(
                [{'role': 'system', 'content': 'Shared rules.'}],
                [{'role': 'user', 'content': 'Build a box.'}],
                [DynamicContextSection(f'doc_{index}', [{'role': 'system', 'content': 'Use the Box SOP.'}])
                 for index in range(section_count)],
            )
            return finalize_context_request(assembly, [], [], True, False, target, count_tokens, None)

        for section_count, remaining, budget_gap in ((1, 0, 1), (8, 8, 0)):
            with self.subTest(section_count=section_count):
                full_request = assemble(section_count, 10000)
                target = count_tokens(full_request.messages, full_request.tools) - budget_gap
                request = assemble(section_count, target)

                self.assertTrue(request.budget_result.within_budget)
                self.assertEqual(request.budget_result.final_tokens, count_tokens(request.messages, request.tools))
                self.assertEqual(request.messages[-1]['content'].count('Use the Box SOP.'), remaining)

    def test_final_request_reports_only_rendered_dynamic_sections(self):
        memory_text = '[M1] Use the Box SOP.  '

        def count_tokens(messages, tools):
            return sum(8 + len(message.get('content') or '') for message in messages)

        def assemble(limit, include_memory=True):
            sections = [DynamicContextSection('blank', [{'role': 'system', 'content': '   '}], 1)]
            if include_memory:
                sections.append(DynamicContextSection('memory', [{'role': 'system', 'content': memory_text}], 0))
            assembly = build_context([], [{'role': 'user', 'content': 'Earlier notes: ' + memory_text}], sections)
            return finalize_context_request(assembly, [], [], True, False, limit, count_tokens, None)

        retained = assemble(10000)
        self.assertEqual(retained.retained_dynamic_sections, {'memory'})
        self.assertIn(memory_text.strip() + '\n</retrieved_context>', retained.messages[-1]['content'])

        target = assemble(10000, include_memory=False).budget_result.final_tokens
        pruned = assemble(target)
        self.assertTrue(pruned.budget_result.within_budget)
        self.assertIn(memory_text, pruned.messages[-1]['content'])
        self.assertNotIn('<retrieved_context>', pruned.messages[-1]['content'])
        self.assertEqual(pruned.retained_dynamic_sections, set())

    def test_final_messages_stay_normalized_after_pruning(self):
        assistant_call = {
            'role': 'assistant',
            'content': None,
            'tool_calls': [{'id': 'call_1', 'function': {'name': 'x', 'arguments': '{}'}}],
            'thinking': 'internal',
            'unexpected': 'remove me',
        }
        assembly = build_context(
            prefix_messages=[{'role': 'system', 'content': 'rules', 'unexpected': 'remove me'}],
            history_messages=[
                {'role': 'user', 'content': 'old'},
                assistant_call,
                {'role': 'tool', 'tool_call_id': 'call_1', 'content': 'result'},
                {'role': 'user', 'content': 'current'},
            ],
            dynamic_sections=[],
        )
        result = finalize_context_request(
            assembly,
            selected_tools=[],
            registry_tools=[],
            supports_vision=True,
            is_reasoning_model=True,
            context_limit=100,
            count_tokens=lambda messages, tools: len(messages),
            summarize_tool_content=None,
        )
        self.assertTrue(result.budget_result.within_budget)
        self.assertTrue(all('unexpected' not in message for message in result.messages))
        normalized_call = next(message for message in result.messages if message.get('tool_calls'))
        normalized_result = next(message for message in result.messages if message.get('role') == 'tool')
        self.assertEqual(normalized_call['tool_calls'][0]['id'], normalized_result['tool_call_id'])
        self.assertIsNone(normalized_call['content'])
        self.assertEqual(normalized_call['reasoning_content'], '')


if __name__ == '__main__':
    unittest.main()
