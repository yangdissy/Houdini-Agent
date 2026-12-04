import unittest
from unittest.mock import MagicMock, patch

from houdini_agent.utils.mcp import client as mcp_client


class SceneSnapshotTest(unittest.TestCase):
    def test_snapshot_depth_limit(self) -> None:
        root, leaf = MagicMock(), MagicMock()
        root.children.return_value = (leaf,)
        leaf.children.return_value = ()
        client = object.__new__(mcp_client.HoudiniMCP)
        with patch.object(mcp_client, "hou") as hou:
            hou.node.return_value = root
            for depth, count, truncated in ((0, 1, True), (1, 2, False)):
                with self.subTest(depth=depth):
                    ok, snapshot = client.get_scene_snapshot(max_depth=depth)
                    self.assertTrue(ok, snapshot)
                    self.assertEqual(snapshot["node_count"], count)
                    self.assertIs(snapshot["truncated"], truncated)