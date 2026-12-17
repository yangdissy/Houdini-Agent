import unittest

from houdini_agent.core.visual_acceptance import VisualAcceptance, allow_capture_for_request
from houdini_agent.core.agent_request_assembly import ToolExposureState
from houdini_agent.utils.tool_registry import ToolRegistry


def event(name, args, **result):
    return {'tool_name': name, 'arguments': args, 'result': dict({'success': True}, **result)}


class VisualAcceptanceTest(unittest.TestCase):
    def test_layout_uses_last_edit_not_old_image_or_wrong_network(self):
        gate = VisualAcceptance(True, '整理节点')
        move = event('set_node_position', {'node_path': '/obj/geo1/OUT'})
        shot = event('capture_network', {'network_path': '/obj/geo1'}, network_path='/obj/geo1', _viewport_image='encoded')
        history = [move, shot, move, event('capture_network', {'network_path': '/obj/other'}, _viewport_image='encoded')]
        self.assertEqual(gate.next_capture(history), ('capture_network', {'network_path': '/obj/geo1'}))
        self.assertIsNone(gate.next_capture(history))
        self.assertIn('未完成视觉验收', gate.notice(history))
        history.append(shot)
        self.assertEqual(gate.notice(history), '')
        self.assertIsNone(gate.next_capture(history))

    def test_prepared_plan_automatically_captures_without_user_or_model_request(self):
        from unittest import mock
        from tests.test_ai_client_thinking import AIClientThinkingHintTest
        from houdini_agent.core.agent_execution import execute_agent_request, ExecutionEvents
        from houdini_agent.core.agent_request_assembly import AgentRequest
        from houdini_agent.core.streaming_tool_executor import StreamingToolExecutor
        message = '把 OUT 节点移动到右侧'
        schemas = [{'type': 'function', 'function': {'name': n, 'description': n, 'parameters': {}}}
                   for n in ('set_node_position', 'capture_network')]
        args = {'node_path': '/obj/g/OUT', 'x': 2, 'y': 0}
        for native in (True, False):
            with self.subTest(native=native):
                import json
                done = {'type': 'done', 'finish_reason': 'stop'}
                call = {'type': 'tool_call', 'tool_call': {'id': 'a', 'type': 'function', 'function': {
                    'name': 'set_node_position', 'arguments': json.dumps(args)}}} if native else {
                    'type': 'content', 'content': '```json\n' + json.dumps({'tool': 'set_node_position', 'args': args}) + '\n```'}
                client = AIClientThinkingHintTest._loop_client([[call, done],
                    [{'type': 'content', 'content': 'Moved.'}, done],
                    [{'type': 'content', 'content': 'OUT 已在右侧，但线仍有交叉。'}, done]])
                client._supports_function_calling = mock.Mock(return_value=native)
                handler = mock.Mock(side_effect=lambda name, args: {'success': True, 'result': 'ok', **(
                    {'_viewport_image': 'aW1n', 'network_path': '/obj/g'} if name == 'capture_network' else {})})
                client._get_streaming_tool_executor.return_value = StreamingToolExecutor(handler, None, None)
                sink = mock.Mock()
                reg = ToolRegistry()
                reg.register_core_tools(schemas)
                exposure = ToolExposureState(reg, schemas[:1], mode='plan_executing')
                result = execute_agent_request(client, AgentRequest([{'role': 'user', 'content': message}], schemas[:1], None),
                    mode='plan_executing', model='m', provider='p', enable_thinking=False, supports_vision=True,
                    context_limit=16000, tool_exposure=exposure, plan_resume=lambda: None, initial_actual_tokens=0,
                    run_limits={'max_iterations': 6, 'max_tool_calls': 6}, state_context='', user_message=message,
                    events=ExecutionEvents(sink.generating, sink.content, sink.thinking, sink.tool_call,
                                           sink.tool_result, sink.delta, sink.iteration, sink.compacted))
                self.assertTrue(result['ok'], result)
                self.assertEqual(handler.call_args_list, [mock.call('set_node_position', args),
                                                         mock.call('capture_network', {'network_path': '/obj/g'})])
                request = client.chat_stream.call_args_list[-1].kwargs['messages']
                self.assertTrue(any(part.get('type') == 'image_url' for m in request if isinstance(m['content'], list)
                                    for part in m['content']))
                self.assertIn('线仍有交叉', result.get('final_content') or result['content'])

    def test_camera_requires_its_actual_post_edit_image(self):
        gate = VisualAcceptance(True, '改焦距')
        history = [event('set_node_parameter', {'node_path': '/obj/shotA'}, camera_path='/obj/shotA'),
                   event('capture_viewport', {}, _viewport_image='wrong', fingerprint={'camera_path': '/obj/shotB'})]
        self.assertEqual(gate.next_capture(history), ('capture_viewport', {'expected_camera_path': '/obj/shotA'}))
        history.append(event('capture_viewport', {}, _viewport_image='right', fingerprint={'camera_path': '/obj/shotA'}))
        self.assertEqual(gate.notice(history), '')

    def test_layout_checks_actual_node_parents_not_active_editor(self):
        gate = VisualAcceptance(True, '整理 OUT')
        layout = event('layout_nodes', {'node_paths': ['/obj/A/OUT']}, verification={
            'network_path': '/obj/B', 'actual_positions': [{'path': '/obj/A/OUT', 'x': 2, 'y': 0}]})
        wrong = event('capture_network', {}, network_path='/obj/B', _viewport_image='B')
        self.assertEqual(gate.next_capture([layout]), ('capture_network', {'network_path': '/obj/A'}))
        self.assertIn('/obj/A', gate.notice([layout, wrong]))

    def test_batch_camera_edit_and_switch_are_separate_obligations(self):
        gate = VisualAcceptance(True, '改镜头 A 焦距，再切 B')
        a = event('batch_set_parameters', {'node_paths': ['/obj/A'], 'param_name': 'focal'},
                  data={'set': [{'path': '/obj/A', 'value': 50}], 'failed': []})
        b = event('set_viewport_camera', {'action': 'look_through', 'camera_path': '/obj/B'},
                  verification={'camera_path': '/obj/B', 'viewport': 'persp1'})
        wrong = event('capture_viewport', {}, fingerprint={'camera_path': '/obj/B', 'viewport': 'top1'}, _viewport_image='B')
        history = [a, b, wrong]
        self.assertEqual(gate.next_capture(history), ('capture_viewport', {'expected_camera_path': '/obj/A'}))
        self.assertEqual(gate.next_capture(history), ('capture_viewport', {'expected_camera_path': '/obj/B', 'expected_viewport': 'persp1'}))
        history.append(event('capture_viewport', {}, fingerprint={'camera_path': '/obj/B', 'viewport': 'persp1'}, _viewport_image='B'))
        self.assertIn('/obj/A', gate.notice(history))
        self.assertNotIn('/obj/B', gate.notice(history))
        history.append(event('capture_viewport', {}, fingerprint={'camera_path': '/obj/A', 'viewport': 'persp1'}, _viewport_image='A'))
        self.assertEqual(gate.notice(history), '')

    def test_does_not_capture_failed_preflight_nonvisual_or_read_only(self):
        gate = VisualAcceptance(True, '只修改地形缓存路径')
        history = [event('inspect_node', {}), event('layout_nodes', {'network_path': '/obj/g'}, success=False),
                   event('create_nodes_batch', {'parent_path': '/obj/g', 'dry_run': True}),
                   event('set_node_parameter', {'node_path': '/obj/g/cache', 'param_name': 'file'})]
        self.assertIsNone(gate.next_capture(history))
        self.assertEqual(gate.notice(history), '')

    def test_gate_does_not_schedule_a_panel_outside_this_turns_permission(self):
        history = [event('set_node_position', {'node_path': '/obj/g/OUT'}),
                   event('set_viewport_camera', {'action': 'look_through', 'camera_path': '/obj/cam1'},
                         verification={'camera_path': '/obj/cam1', 'viewport': 'persp1'})]
        gate = VisualAcceptance(True, '只截节点图', allowed_tools={'capture_network'})
        self.assertEqual(gate.next_capture(history), ('capture_network', {'network_path': '/obj/g'}))
        self.assertIsNone(gate.next_capture(history))
        self.assertNotIn('/obj/cam1', gate.notice(history))
        gate = VisualAcceptance(True, '不要截图', allowed_tools=set())
        self.assertIsNone(gate.next_capture(history))
        self.assertEqual(gate.notice(history), '')

    def test_nonvision_and_failure_are_not_passes(self):
        history = [event('layout_nodes', {'network_path': '/obj/g'}), event('capture_network', {}, success=False)]
        gate = VisualAcceptance(False, '整理节点')
        self.assertIsNone(gate.next_capture(history))
        self.assertIn('不支持图片', gate.notice(history))
        gate = VisualAcceptance(True, '整理节点')
        self.assertIsNotNone(gate.next_capture(history))
        gate.note_unavailable('capture_network', 'blocked')
        self.assertIsNone(gate.next_capture(history))
        self.assertIn('/obj/g', gate.notice(history))

    def test_switch_and_explicit_no_screenshots(self):
        self.assertTrue(allow_capture_for_request(True, '整理节点'))
        self.assertFalse(allow_capture_for_request(False, '整理节点'))
        for message in ('请截图', '请截一张图', '看看节点图'):
            self.assertTrue(allow_capture_for_request(False, message))
        self.assertFalse(allow_capture_for_request(False, '怎么关闭截图功能？'))
        for msg in ('这次不要截图', 'do not take screenshots', '禁止视觉验收'):
            self.assertFalse(allow_capture_for_request(True, msg))
        reg = ToolRegistry()
        schemas = [{'type': 'function', 'function': {'name': n, 'description': n, 'parameters': {}}}
                   for n in ('capture_network', 'visual_review', 'capture_viewport', 'inspect_node')]
        reg.register_core_tools(schemas)
        exp = ToolExposureState(reg, schemas, allow_capture=False)
        self.assertEqual(exp.exposed_names(), {'inspect_node'})
        for name in ('capture_network', 'visual_review', 'capture_viewport'):
            self.assertFalse(exp.load(name)['success'])
