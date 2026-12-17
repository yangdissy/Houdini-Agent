# -*- coding: utf-8 -*-

import base64
import unittest
import sys
import tempfile
from pathlib import Path
from unittest import mock

for name in ("requests", "trafilatura"):
    if name not in sys.modules:
        sys.modules[name] = mock.MagicMock(name=name)

from houdini_agent.core.agent_request_assembly import finalize_tools
from houdini_agent.utils.ai_client import HOUDINI_TOOLS
from houdini_agent.utils.mcp import client as mcp_client
from houdini_agent.utils.mcp.client import HoudiniMCP, compare_capture_fingerprints
from houdini_agent.utils.tool_registry import ToolRegistry


class VisualReviewContractTest(unittest.TestCase):
    def test_fingerprints_are_comparable_only_for_matching_camera_views(self):
        before = {
            "frame": 12.5,
            "viewport": "persp1",
            "camera_mode": "camera",
            "camera_path": "/obj/cam1",
            "resolution": [800, 450],
            "target_path": "/obj/geo1",
        }

        self.assertEqual(compare_capture_fingerprints(before, dict(before)), {
            "status": "comparable",
            "reason": "matching_camera_view",
        })

        free_view = dict(before, camera_mode="free", camera_path="")
        self.assertEqual(
            compare_capture_fingerprints(free_view, dict(free_view))["status"],
            "incomparable",
        )
        unknown = dict(before, viewport="")
        self.assertEqual(
            compare_capture_fingerprints(unknown, dict(unknown))["status"],
            "incomparable",
        )
        changed = dict(before, frame=13.0)
        self.assertEqual(
            compare_capture_fingerprints(before, changed)["status"],
            "incomparable",
        )

    def test_capture_primitive_returns_bytes_and_preserves_subframe(self):
        client = object.__new__(HoudiniMCP)
        viewport = mock.Mock()
        viewport.name.return_value = "persp1"
        viewport.cameraPath.return_value = "/obj/cam1"
        viewer = mock.Mock()
        viewer.curViewport.return_value = viewport
        settings = viewer.flipbookSettings.return_value.stash.return_value

        def write_capture(current_viewport, flipbook_settings):
            self.assertIs(current_viewport, viewport)
            self.assertIs(flipbook_settings, settings)
            settings.renderAllViewports.assert_called_with(False)
            viewer.flipbookSettings.return_value.renderAllViewports.assert_not_called()
            Path(flipbook_settings.output.call_args.args[0]).write_bytes(b"jpeg-data")

        viewer.flipbook.side_effect = write_capture
        desktop = mock.Mock()
        desktop.paneTabOfType.return_value = viewer
        hou = mock.Mock()
        hou.ui.curDesktop.return_value = desktop
        hou.frame.return_value = 12.5

        with mock.patch.object(mcp_client, "hou", hou):
            capture = client._capture_viewport({"width": 800, "height": 450})
            args = {"width": 800, "height": 450, "expected_camera_path": "/obj/cam1"}
            result = client._tool_capture_viewport(args)
            self.assertEqual(result['fingerprint']['camera_path'], '/obj/cam1')
            viewport.cameraPath.side_effect = ['/obj/cam2', '/obj/cam1', '/obj/cam2']
            for _ in range(2):
                rejected = client._tool_capture_viewport(args)
                self.assertEqual(rejected['failure_stage'], 'camera_mismatch')
                self.assertNotIn('_viewport_image', rejected)
            viewport.name.return_value = 'top1'
            rejected = client._tool_capture_viewport(dict(args, expected_viewport='persp1'))
            self.assertEqual(rejected['failure_stage'], 'viewport_mismatch')
            self.assertNotIn('_viewport_image', rejected)
            self.assertEqual(viewer.flipbook.call_count, 3)

        self.assertTrue(capture["success"])
        self.assertEqual(capture["image_bytes"], b"jpeg-data")
        self.assertEqual(capture["media_type"], "image/jpeg")
        self.assertEqual(capture["fingerprint"]["frame"], 12.5)
        self.assertEqual(capture["fingerprint"]["viewport"], "persp1")
        self.assertEqual(capture["fingerprint"]["resolution"], [800, 450])
        settings.useResolution.assert_called_with(True)
        self.assertTrue(result["success"])
        self.assertEqual(result["_viewport_image"], "anBlZy1kYXRh")

    def test_capture_cleans_its_temp_files_when_flipbook_fails(self):
        client = object.__new__(HoudiniMCP)
        viewer = mock.Mock()
        settings = viewer.flipbookSettings.return_value.stash.return_value

        def fail_after_writing(viewport, flipbook_settings):
            Path(flipbook_settings.output.call_args.args[0]).write_bytes(b"partial")
            raise RuntimeError("capture failed")

        viewer.flipbook.side_effect = fail_after_writing
        desktop = mock.Mock()
        desktop.paneTabOfType.return_value = viewer
        hou = mock.Mock()
        hou.ui.curDesktop.return_value = desktop
        hou.frame.return_value = 12.5

        with tempfile.TemporaryDirectory() as temp_root:
            old_capture = Path(temp_root) / "houdini_viewport_old.jpg"
            old_capture.write_bytes(b"old")
            with mock.patch.object(mcp_client, "hou", hou), mock.patch(
                "tempfile.gettempdir", return_value=temp_root
            ):
                result = client._tool_capture_viewport({})

            self.assertFalse(result["success"])
            self.assertEqual(list(Path(temp_root).iterdir()), [old_capture])

    def test_schema_dispatch_and_registry_metadata_are_aligned(self):
        schemas = {
            schema["function"]["name"]: schema
            for schema in HOUDINI_TOOLS
        }
        self.assertIn("visual_review", schemas)
        self.assertEqual(
            HoudiniMCP._TOOL_DISPATCH["visual_review"],
            "_tool_visual_review",
        )

        registry = ToolRegistry()
        registry.register_core_tools(HOUDINI_TOOLS)
        meta = registry.get_meta("visual_review")
        self.assertEqual(meta.risk_level, "low")
        self.assertIn("readonly", meta.tags)
        self.assertIn("ask", meta.modes)
        self.assertFalse(meta.requires_confirmation)
        self.assertEqual(meta.path_kinds["target_path"], "node")

    def test_handler_reuses_capture_and_adds_review_contract(self):
        client = object.__new__(HoudiniMCP)
        capture = {
            "success": True,
            "result": "captured",
            "_viewport_image": "encoded",
            "_image_media_type": "image/jpeg",
        }
        client._tool_capture_viewport = mock.Mock(return_value=capture)
        client._prepare_visual_review_target = mock.Mock(return_value=({"freshness": "fresh"}, None))

        result = client._tool_visual_review({
            "review_type": "composition",
            "target_path": "/obj/geo1",
            "visual_goal": "clean product shot",
            "width": 800,
            "height": 450,
        })

        client._tool_capture_viewport.assert_called_once_with({
            "width": 800,
            "height": 450,
            "target_path": "/obj/geo1",
        })
        self.assertTrue(result["success"])
        self.assertEqual(result["review_type"], "composition")
        self.assertEqual(result["framing"], "current")
        self.assertEqual(result["target_path"], "/obj/geo1")
        self.assertEqual(result["technical_status"], "not_evaluated")
        self.assertEqual(result["visual_status"], "pending_model_review")
        self.assertIn("clean product shot", result["_image_prompt"])
        self.assertEqual(result["_viewport_image"], "encoded")

    def test_handler_rejects_unknown_review_type_without_capture(self):
        client = object.__new__(HoudiniMCP)
        client._tool_capture_viewport = mock.Mock()
        client._prepare_visual_review_target = mock.Mock()

        result = client._tool_visual_review({"review_type": "beauty"})

        self.assertFalse(result["success"])
        self.assertIn("review_type", result["error"])
        client._tool_capture_viewport.assert_not_called()

    def test_handler_preserves_capture_failure_without_claiming_review(self):
        client = object.__new__(HoudiniMCP)
        client._tool_capture_viewport = mock.Mock(return_value={
            "success": False,
            "error": "找不到 Scene Viewer 面板",
        })
        client._prepare_visual_review_target = mock.Mock(return_value=({}, None))

        result = client._tool_visual_review({"review_type": "general"})

        self.assertEqual(result, {
            "success": False,
            "error": "找不到 Scene Viewer 面板",
        })
        self.assertNotIn("visual_status", result)

    def test_geometry_review_frames_target_and_restores_view(self):
        client = object.__new__(HoudiniMCP)
        viewport = mock.Mock()
        viewport.camera.return_value = None
        camera_state = mock.Mock()
        viewport.defaultCamera.return_value.stash.return_value = camera_state
        viewer = mock.Mock()
        viewer.curViewport.return_value = viewport
        desktop = mock.Mock()
        desktop.paneTabOfType.return_value = viewer
        geometry = mock.Mock()
        bbox = mock.Mock()
        geometry.boundingBox.return_value = bbox
        node = mock.Mock()
        node.needsToCook.return_value = False
        node.geometry.return_value = geometry
        client._resolve_geometry_node = mock.Mock(return_value=(node, None))
        client._tool_capture_viewport = mock.Mock(return_value={
            "success": True,
            "result": "captured",
            "_viewport_image": "encoded",
            "_image_media_type": "image/jpeg",
        })
        hou = mock.Mock()
        hou.ui.curDesktop.return_value = desktop
        hou.updateModeSetting.return_value = "AutoUpdate"
        hou.updateMode.Manual = "Manual"

        with mock.patch.object(mcp_client, "hou", hou):
            result = client._tool_visual_review({
                "review_type": "geometry",
                "target_path": "/obj/geo1/OUT",
            })

        self.assertTrue(result["success"])
        self.assertEqual(result["framing"], "target")
        viewport.frameBoundingBox.assert_called_once_with(bbox)
        viewport.setDefaultCamera.assert_called_once_with(camera_state)

        with mock.patch.object(mcp_client, "hou", hou):
            args = {"review_type": "geometry", "target_path": "/obj/geo1/OUT"}
            viewport.draw.side_effect = [RuntimeError("frame draw"), None]
            client._tool_capture_viewport.reset_mock()
            failed = client._tool_visual_review(args)
            self.assertEqual(failed["failure_stage"], "frame")
            self.assertTrue(failed["restore_succeeded"])
            client._tool_capture_viewport.assert_not_called()
            viewport.draw.side_effect = None
            viewport.setDefaultCamera.side_effect = RuntimeError("restore camera")
            failed = client._tool_visual_review(args)
            self.assertFalse(failed["success"])
            self.assertTrue(failed["capture_succeeded"])
            self.assertFalse(failed["restore_succeeded"])
            self.assertIn("restore camera", failed["error"])

    def test_camera_view_keeps_default_framing_and_marks_visibility_unknown(self):
        client = object.__new__(HoudiniMCP)
        node = mock.Mock()
        node.needsToCook.return_value = False
        client._resolve_geometry_node = mock.Mock(return_value=(node, None))
        client._tool_capture_viewport = mock.Mock(return_value={
            "success": True, "result": "captured", "_viewport_image": "encoded",
        })
        viewport = mock.Mock()
        viewport.camera.return_value = mock.Mock()
        viewer = mock.Mock()
        viewer.curViewport.return_value = viewport
        hou = mock.Mock()
        hou.ui.curDesktop.return_value.paneTabOfType.return_value = viewer
        hou.updateModeSetting.return_value = "AutoUpdate"
        hou.updateMode.Manual = "Manual"

        with mock.patch.object(mcp_client, "hou", hou):
            result = client._tool_visual_review({
                "review_type": "geometry", "target_path": "/obj/geo1/OUT",
            })

        self.assertTrue(result["success"])
        self.assertEqual(result["framing"], "current")
        self.assertEqual(result["capture_preparation"]["target_visibility"], "unknown")
        self.assertEqual(result["visual_status"], "pending_model_review")
        self.assertIn("unable_to_assess", result["_image_prompt"])
        viewport.frameBoundingBox.assert_not_called()
        viewport.frameAll.assert_not_called()
        client._tool_capture_viewport.assert_called_once()

    def test_camera_view_rejects_explicit_target_framing(self):
        client = object.__new__(HoudiniMCP)
        node = mock.Mock()
        node.needsToCook.return_value = False
        client._resolve_geometry_node = mock.Mock(return_value=(node, None))
        client._tool_capture_viewport = mock.Mock()
        viewport = mock.Mock()
        viewport.camera.return_value = mock.Mock()
        hou = mock.Mock()
        hou.ui.curDesktop.return_value.paneTabOfType.return_value.curViewport.return_value = viewport
        hou.updateModeSetting.return_value = "AutoUpdate"
        hou.updateMode.Manual = "Manual"

        with mock.patch.object(mcp_client, "hou", hou):
            result = client._tool_visual_review({
                "review_type": "geometry", "target_path": "/obj/geo1/OUT",
                "framing": "target",
            })

        self.assertFalse(result["success"])
        self.assertEqual(result["failure_stage"], "frame")
        viewport.frameBoundingBox.assert_not_called()
        client._tool_capture_viewport.assert_not_called()

    def test_visual_review_fails_closed_when_manual_validation_fails(self):
        client = object.__new__(HoudiniMCP)
        node = mock.Mock()
        node.needsToCook.return_value = True
        client._resolve_geometry_node = mock.Mock(return_value=(node, None))
        client._tool_temporary_auto_validate_geometry = mock.Mock(return_value={
            "success": False,
            "error": "cook failed",
        })
        client._tool_capture_viewport = mock.Mock()
        hou = mock.Mock()
        hou.updateModeSetting.return_value = hou.updateMode.Manual

        with mock.patch.object(mcp_client, "hou", hou):
            result = client._tool_visual_review({
                "review_type": "geometry",
                "target_path": "/obj/geo1/OUT",
            })

        self.assertFalse(result["success"])
        self.assertEqual(result["failure_stage"], "cook")
        client._tool_capture_viewport.assert_not_called()

    def test_target_framing_failure_is_reported_before_capture(self):
        client = object.__new__(HoudiniMCP)
        node = mock.Mock()
        node.needsToCook.return_value = False
        node.geometry.side_effect = RuntimeError("no geometry")
        client._resolve_geometry_node = mock.Mock(return_value=(node, None))
        client._tool_capture_viewport = mock.Mock()
        viewport = mock.Mock()
        viewport.camera.return_value = None
        viewer = mock.Mock()
        viewer.curViewport.return_value = viewport
        desktop = mock.Mock()
        desktop.paneTabOfType.return_value = viewer
        hou = mock.Mock()
        hou.ui.curDesktop.return_value = desktop
        hou.updateModeSetting.return_value = "AutoUpdate"
        hou.updateMode.Manual = "Manual"

        with mock.patch.object(mcp_client, "hou", hou):
            result = client._tool_visual_review({
                "review_type": "geometry",
                "target_path": "/obj/geo1",
            })

        self.assertFalse(result["success"])
        self.assertEqual(result["failure_stage"], "frame")
        client._tool_capture_viewport.assert_not_called()


class CaptureNetworkTest(unittest.TestCase):
    NODE_PATHS = ["/obj/geo1/box1", "/obj/geo1/scatter1"]

    def _scene(self, images):
        """Mock a visible network editor showing /obj/geo1; each grab yields the next image."""
        network = mock.Mock()
        network.path.return_value = "/obj/geo1"
        nodes = {}
        for path, position in zip(self.NODE_PATHS, ((0.0, 0.0), (2.0, -4.0))):
            node = mock.Mock()
            node.path.return_value = path
            node.position.return_value = position
            node.parent.return_value = network
            nodes[path] = node
        pixmaps = []
        for image in images:
            pixmap = mock.Mock()
            pixmap.toImage.return_value = image
            pixmap.width.return_value = 800
            pixmap.height.return_value = 600
            pixmap.save.side_effect = lambda path, fmt: Path(path).write_bytes(b"png-data")
            pixmaps.append(pixmap)
        hou = mock.Mock()
        editor = mock.Mock()
        editor.type.return_value = hou.paneTabType.NetworkEditor
        editor.pwd.return_value = network
        editor.visibleBounds.return_value = "user view"
        hou.ui.curDesktop.return_value.paneTabs.return_value = [editor]
        hou.node.side_effect = nodes.get
        hou.qt.mainWindow.return_value.screen.return_value.grabWindow.side_effect = pixmaps
        return hou, editor, network

    def _capture(self, hou, args):
        client = object.__new__(HoudiniMCP)
        with mock.patch.object(mcp_client, "hou", hou):
            framed = client._tool_capture_network(args)
            if not framed.get("_capture_pending"):
                return framed
            return client._tool_capture_network(dict(args, _stage="grab"))

    def test_current_framing_reads_visible_pixels_without_touching_network_or_view(self):
        hou, editor, network = self._scene(images=['as shown'])
        result = self._capture(hou, {'framing': 'current'})
        self.assertTrue(result['success'], result)
        self.assertIn('当前视图', result['_image_prompt'])
        self.assertEqual(result['_viewport_image'], base64.b64encode(b'png-data').decode())
        editor.setPwd.assert_not_called()
        editor.setVisibleBounds.assert_not_called()
        network.children.assert_not_called()
        self.assertFalse(self._capture(hou, {'framing': 'current', 'node_paths': self.NODE_PATHS})['success'])

    def test_first_call_only_frames_and_leaves_the_grab_to_a_second_call(self):
        hou, editor, _ = self._scene(images=["before", "framed"])
        client = object.__new__(HoudiniMCP)

        with mock.patch.object(mcp_client, "hou", hou):
            framed = client._tool_capture_network({"node_paths": self.NODE_PATHS})

        self.assertTrue(framed["_capture_pending"])
        self.assertNotIn("_viewport_image", framed)
        editor.setVisibleBounds.assert_called_once_with(hou.BoundingRect.return_value)
        self.assertEqual(hou.qt.mainWindow.return_value.screen.return_value.grabWindow.call_count, 1)

    def test_frames_requested_nodes_and_restores_the_user_view(self):
        hou, editor, _ = self._scene(images=["before", "framed"])

        result = self._capture(hou, {"node_paths": self.NODE_PATHS})

        self.assertTrue(result["success"])
        self.assertEqual(result["_viewport_image"], base64.b64encode(b"png-data").decode())
        self.assertEqual(result["_image_media_type"], "image/png")
        self.assertIn("/obj/geo1", result["_image_prompt"])
        left, bottom, right, top = hou.BoundingRect.call_args.args
        self.assertEqual((left, bottom, top), (-1.0, -5.0, 1.5))
        self.assertAlmostEqual(right, 6.36, places=6)
        self.assertEqual(editor.setVisibleBounds.call_args_list, [
            mock.call(hou.BoundingRect.return_value),
            mock.call("user view"),
        ])
        editor.setPwd.assert_not_called()

    def test_unrefreshed_screen_fails_instead_of_returning_the_old_picture(self):
        hou, editor, _ = self._scene(images=["same", "same"])

        result = self._capture(hou, {"node_paths": self.NODE_PATHS})

        self.assertFalse(result["success"])
        self.assertEqual(result["failure_stage"], "refresh")
        self.assertNotIn("_viewport_image", result)
        self.assertEqual(editor.setVisibleBounds.call_args_list[-1], mock.call("user view"))

    def test_capturing_another_network_switches_back_afterwards(self):
        hou, editor, network = self._scene(images=["before", "framed"])
        user_network = mock.Mock()
        editor.pwd.return_value = user_network

        result = self._capture(hou, {"node_paths": self.NODE_PATHS})

        self.assertTrue(result["success"])
        self.assertEqual(
            editor.setPwd.call_args_list, [mock.call(network), mock.call(user_network)],
        )

    def test_missing_panel_geometry_never_falls_back_to_desktop_capture(self):
        hou, editor, _ = self._scene(images=[])
        editor.qtScreenGeometry = None
        for framing in ('current', 'fit'):
            result = self._capture(hou, {'framing': framing})
            self.assertEqual(result['failure_stage'], 'unsupported_host')
            self.assertIn('get_network_structure', result['error'])
            self.assertNotIn('_viewport_image', result)
        hou.qt.mainWindow.assert_not_called()
        editor.setVisibleBounds.assert_not_called()

    def test_hidden_network_editor_is_reported(self):
        hou, editor, _ = self._scene(images=[])
        editor.isCurrentTab.return_value = False

        result = self._capture(hou, {"node_paths": self.NODE_PATHS})

        self.assertFalse(result["success"])
        self.assertIn("网络编辑器", result["error"])

    def test_registered_as_readonly_capture_hidden_from_non_vision_models(self):
        self.assertEqual(HoudiniMCP._TOOL_DISPATCH["capture_network"], "_tool_capture_network")
        registry = ToolRegistry()
        registry.register_core_tools(HOUDINI_TOOLS)
        meta = registry.get_meta("capture_network")

        self.assertEqual(meta.risk_level, "low")
        self.assertIn("readonly", meta.tags)
        self.assertIn("ask", meta.modes)
        self.assertFalse(meta.requires_confirmation)
        self.assertNotIn(
            "capture_network", registry.build_streaming_executor_profile()["dedup_tools"],
        )
        self.assertEqual(finalize_tools([], [meta.schema], supports_vision=False), [])
        self.assertEqual(len(finalize_tools([], [meta.schema], supports_vision=True)), 1)


if __name__ == "__main__":
    unittest.main()