# -*- coding: utf-8 -*-
"""Tool dispatch path check (Task 4.2).

验证 _execute_tool_with_policy 真正到达 policy gate 与主线程执行 slot，
确保 tool_execution_mixin 迁移后派发路径未被破坏。
无需 QApplication：用 object.__new__ 绕过 Qt 构造，桩替依赖。
"""

import unittest
from unittest import mock

from tests.test_import_smoke import (
    _install_hou_stub,
    _install_qt_stubs,
    _install_thirdparty_stubs,
)

_install_hou_stub()
_install_thirdparty_stubs()
_install_qt_stubs()

from houdini_agent.ui.ai_tab import AITab


class ToolDispatchPathTest(unittest.TestCase):
    def test_mixin_provides_dispatch_methods(self):
        """迁移后方法不在 ai_tab 类体，但可通过 MRO 调用。"""
        import houdini_agent.ui.ai_tab as ai_tab_mod
        for name in (
            "_execute_tool_with_policy",
            "_execute_tool_impl",
            "_execute_tool_in_main_thread",
            "_execute_tool_in_bg",
            "_execute_tools_batch_in_main_thread",
            "_on_execute_tool_main_thread",
        ):
            self.assertTrue(
                callable(getattr(AITab, name, None)),
                msg="%s should be callable on AITab via mixin" % name,
            )
            self.assertNotIn(
                name,
                ai_tab_mod.AITab.__dict__,
                msg="%s should have moved out of ai_tab.py class body" % name,
            )

    def test_viewport_camera_looks_through_and_releases_without_writing_camera(self):
        from houdini_agent.utils.mcp import client
        mcp = object.__new__(client.HoudiniMCP)
        with mock.patch.object(client, 'hou') as host:
            cam = host.node.return_value
            cam.path.return_value = path = '/obj/cam1'
            cam.type.return_value.name.return_value = 'cam'
            cam.type.return_value.category.return_value = host.objNodeTypeCategory.return_value
            viewport = host.ui.curDesktop.return_value.paneTabOfType.return_value.curViewport.return_value
            viewport.name.return_value = 'persp1'
            viewport.cameraPath.side_effect = ['', path, path, '']
            result = mcp._tool_set_viewport_camera({'action': 'look_through', 'camera_path': path})
            self.assertTrue(result['success'], result)
            self.assertEqual(result['verification']['camera_path'], path)
            viewport.setCamera.assert_called_once_with(cam)
            free = mcp._tool_set_viewport_camera({'action': 'free'})
            self.assertTrue(free['success'], free)
            self.assertIsNone(free['verification']['camera_path'])
            self.assertEqual(free['verification']['previous_camera_path'], path)
            viewport.useDefaultCamera.assert_called_once_with()
            viewport.saveViewToCamera.assert_not_called()
            viewport.lockCameraToView.assert_not_called()
            cam.setWorldTransform.assert_not_called()

    def test_batch_parameter_receipt_identifies_only_successful_camera_targets(self):
        from houdini_agent.utils.mcp import client
        mcp = object.__new__(client.HoudiniMCP)
        mcp.batch_set_parameters = mock.Mock(return_value=(True, {
            'summary': '2/3', 'set': [{'path': '/obj/A'}, {'path': '/obj/geo1'}],
            'failed': [{'path': '/obj/B', 'error': 'locked'}]}))
        with mock.patch.object(client, 'hou') as host:
            a, geo = mock.Mock(), mock.Mock()
            a.path.return_value = '/obj/A'
            a.type.return_value.name.return_value = 'cam'
            a.type.return_value.category.return_value = host.objNodeTypeCategory.return_value
            geo.type.return_value.name.return_value = 'geo'
            host.node.side_effect = {'/obj/A': a, '/obj/geo1': geo}.get
            result = mcp._tool_batch_set_parameters({'node_paths': ['/obj/A', '/obj/B', '/obj/geo1'],
                                                     'param_name': 'tx', 'value': 1})
        self.assertTrue(result['success'])
        self.assertEqual(result['camera_paths'], ['/obj/A'])
        self.assertNotIn(mock.call('/obj/B'), host.node.call_args_list)

    def test_camera_rejects_invalid_target_and_reports_failed_readback(self):
        from houdini_agent.utils.mcp import client
        mcp = object.__new__(client.HoudiniMCP)
        with mock.patch.object(client, 'hou') as host:
            cam = host.node.return_value
            cam.path.return_value = '/obj/light1'
            cam.type.return_value.name.return_value = 'hlight'
            for args in ({'action': 'free', 'camera_path': '/obj/cam1'},
                         {'action': 'look_through', 'camera_path': 'cam1'},
                         {'action': 'look_through', 'camera_path': '/obj/light1'}):
                self.assertFalse(mcp._tool_set_viewport_camera(args)['success'])
            host.ui.curDesktop.assert_not_called()
            viewer = host.ui.curDesktop.return_value.paneTabOfType
            cam.path.return_value = path = '/obj/cam1'
            cam.type.return_value.name.return_value = 'cam'
            cam.type.return_value.category.return_value = host.objNodeTypeCategory.return_value
            args = {'action': 'look_through', 'camera_path': path}
            viewer.return_value.curViewport.return_value.cameraPath.return_value = ''
            self.assertFalse(mcp._tool_set_viewport_camera(args)['success'])
            viewer.return_value = None
            self.assertFalse(mcp._tool_set_viewport_camera(args)['success'])

    def test_node_position_checks_numbers_and_reads_the_actual_position(self):
        from houdini_agent.utils.mcp import client
        mcp = object.__new__(client.HoudiniMCP)
        path = '/obj/geo1/OUT'
        with mock.patch.object(client, 'hou') as host:
            host.Vector2.side_effect = tuple
            node = host.node.return_value
            node.path.return_value = path
            for x in (True, '2', float('nan'), float('inf')):
                self.assertFalse(mcp._tool_set_node_position({'node_path': path, 'x': x, 'y': 1})['success'])
            node.setPosition.assert_not_called()
            node.position.side_effect = [(2, 1), (4, -1), (4, -1), (4, -1)]
            args = {'node_path': path, 'x': 4, 'y': -1}
            result = mcp._tool_set_node_position(args)
            self.assertTrue(result['success'], result)
            self.assertEqual(result['verification']['previous_position'], [2, 1])
            self.assertEqual(result['verification']['position'], [4, -1])
            node.setPosition.assert_called_once_with((4, -1))
            self.assertFalse(mcp._tool_set_node_position(dict(args, x=6))['success'])
            node.setWorldTransform.assert_not_called()

    def test_visual_controls_are_discoverable_guarded_houdini_tools(self):
        from houdini_agent.utils.ai_client import HOUDINI_TOOLS
        from houdini_agent.utils.mcp.client import HoudiniMCP
        from houdini_agent.utils.tool_registry import ToolRegistry
        reg = ToolRegistry()
        reg.register_core_tools(HOUDINI_TOOLS)
        profile = reg.build_streaming_executor_profile()
        for name, prompt in [('set_viewport_camera', '切换到相机'), ('set_node_position', '移动节点')]:
            names = {tool['function']['name'] for tool in reg.select_tools_for_request(prompt)}
            self.assertIn(name, names)
            self.assertTrue(callable(getattr(HoudiniMCP, HoudiniMCP._TOOL_DISPATCH[name])))
            self.assertTrue(reg.get_meta(name).requires_confirmation)
            self.assertIn(name, profile['execution_barrier_tools'])
            self.assertNotIn(name, profile['dedup_tools'])
            for mode in ('agent', 'plan_executing', 'ask', 'plan_planning'):
                self.assertEqual(reg.authorize_dispatch(name, mode, 'houdini')['allowed'],
                                 mode in ('agent', 'plan_executing'))

    def test_capture_network_frames_then_grabs_in_a_second_main_thread_call(self):
        runner = mock.Mock()
        runner._agent_mode = True
        runner._plan_mode = False
        runner._confirm_mode = False
        runner._houdini_main_thread_executor = None
        runner.client.is_stop_requested.return_value = False
        runner._authorize_registry_dispatch.return_value = {
            "allowed": True,
            "meta": mock.Mock(runtime="houdini", requires_confirmation=False),
        }
        runner._execute_tool_in_main_thread.side_effect = [
            {"success": True, "_capture_pending": True},
            {"success": True, "result": "captured"},
        ]
        args = {"node_paths": ["/obj/geo1/box1"]}

        with mock.patch("houdini_agent.core.tool_execution_mixin.time.sleep") as sleep:
            result = AITab._execute_tool_impl(runner, "capture_network", args)

        self.assertEqual(result["result"], "captured")
        self.assertEqual(runner._execute_tool_in_main_thread.call_args_list, [
            mock.call("capture_network", args),
            mock.call("capture_network", {"node_paths": ["/obj/geo1/box1"], "_stage": "grab"}),
        ])
        sleep.assert_called_once()

    def test_capture_network_failure_while_framing_skips_the_grab_call(self):
        runner = mock.Mock()
        runner._agent_mode = True
        runner._plan_mode = False
        runner._confirm_mode = False
        runner._houdini_main_thread_executor = None
        runner.client.is_stop_requested.return_value = False
        runner._authorize_registry_dispatch.return_value = {
            "allowed": True,
            "meta": mock.Mock(runtime="houdini", requires_confirmation=False),
        }
        runner._execute_tool_in_main_thread.return_value = {"success": False, "error": "no editor"}

        result = AITab._execute_tool_impl(runner, "capture_network", {})

        self.assertEqual(result["error"], "no editor")
        runner._execute_tool_in_main_thread.assert_called_once()


if __name__ == "__main__":
    unittest.main()
