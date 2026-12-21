# -*- coding: utf-8 -*-
"""Structured post-write verification for external MCP mutation candidates."""

import json
import unittest
from unittest.mock import Mock, patch

from tests.test_import_smoke import _install_hou_stub, _install_thirdparty_stubs

_install_hou_stub()
_install_thirdparty_stubs()

from houdini_agent.utils.mcp.client import HoudiniMCP


class _Type:
    def __init__(self, name):
        self._name = name

    def name(self):
        return self._name


class _Node:
    def __init__(self, path, node_type="box"):
        self._path = path
        self._type = _Type(node_type)
        self._inputs = {}

    def path(self):
        return self._path

    def type(self):
        return self._type

    def input(self, index):
        return self._inputs.get(index)

    def children(self):
        return tuple(getattr(self, "_children", ()))

    def position(self):
        return getattr(self, "_position", (0.0, 0.0))


class ExternalMCPMutationVerificationTest(unittest.TestCase):
    def test_final_wiring_reads_target_slot_and_upstream_output_without_cook(self):
        client = object.__new__(HoudiniMCP)
        source = _Node("/obj/geo/split1")
        target = Mock()
        target.path.return_value = "/obj/geo/merge1"
        wire = Mock()
        wire.inputIndex.return_value = 2
        wire.inputNode.return_value = source
        wire.outputIndex.return_value = 1
        target.inputConnections.return_value = (wire,)
        target.errors.return_value = target.warnings.return_value = ()
        nodes = {target.path(): target, source.path(): source}
        edge = {"from": source.path(), "output": 1, "to": target.path(), "input": 2}
        args = {"node_paths": list(nodes), "expected_connections": [edge]}
        with patch("houdini_agent.utils.mcp.client.hou") as host:
            host.node.side_effect = nodes.get
            result = client._tool_validate_node_network(args)
            self.assertEqual(json.loads(result["result"])["verified_connections"], [edge])
            wire.outputIndex.return_value = 0
            mismatch = client._tool_validate_node_network(args)
            self.assertFalse(mismatch["success"])
            self.assertIn(source.path() + "[0]", mismatch["error"])
            self.assertIn(target.path() + "[2]", mismatch["error"])
            wire.inputIndex.return_value = 1
            self.assertIn("disconnected", client._tool_validate_node_network(args)["error"])
            target.inputConnections.side_effect = RuntimeError("unavailable")
            self.assertFalse(client._tool_validate_node_network(args)["success"])
        target.cook.assert_not_called()

    def test_create_nodes_batch_enforces_hard_limits_before_mutation(self):
        client = object.__new__(HoudiniMCP)
        calls = []
        client.create_network = lambda plan: calls.append(plan) or (True, "ok")

        too_many_nodes = HoudiniMCP._tool_create_nodes_batch(client, {
            "nodes": [{"id": str(index), "type": "box"} for index in range(26)],
        })
        too_many_connections = HoudiniMCP._tool_create_nodes_batch(client, {
            "nodes": [{"id": "a", "type": "box"}],
            "connections": [{"from": "a", "to": "a"} for _ in range(51)],
        })
        too_many_parameters = HoudiniMCP._tool_create_nodes_batch(client, {
            "nodes": [{
                "id": "a", "type": "box",
                "parameters": {"p%d" % index: index for index in range(101)},
            }],
        })

        self.assertFalse(too_many_nodes["success"])
        self.assertFalse(too_many_connections["success"])
        self.assertFalse(too_many_parameters["success"])
        self.assertEqual(calls, [])

    def test_create_nodes_batch_returns_bounded_verification(self):
        client = object.__new__(HoudiniMCP)
        parent = _Node("/stage", "lopnet")
        created = [_Node("/stage/node%d" % index, "null") for index in range(2)]

        def create_network(plan):
            parent._children = created
            return True, "ok"

        client.create_network = create_network
        hou = type("Hou", (), {"node": staticmethod(lambda path: parent if path == "/stage" else None)})()

        with patch("houdini_agent.utils.mcp.client.hou", hou):
            result = HoudiniMCP._tool_create_nodes_batch(client, {
                "parent_path": "/stage",
                "nodes": [
                    {"id": "a", "type": "null"},
                    {"id": "b", "type": "null"},
                ],
                "connections": [{"from": "a", "to": "b"}],
            })

        self.assertEqual(result["verification"]["status"], "verified")
        self.assertEqual(result["verification"]["created_paths"], ["/stage/node0", "/stage/node1"])

    def test_batch_preview_apply_and_undo_only_touch_returned_node(self):
        import sys
        from tests.test_import_smoke import _install_qt_stubs
        _install_qt_stubs()
        from houdini_agent.ui.tool_result_mixin import ToolResultMixin

        client = object.__new__(HoudiniMCP)
        parent, existing, created = Mock(), Mock(), Mock()
        parent.path.return_value = '/obj/geo1'
        existing.path.return_value = '/obj/geo1/original'
        created.path.return_value = '/obj/geo1/box1'
        created.sessionId.return_value = 17
        created.children.return_value = ()
        created.parms.return_value = ()
        created.position.return_value = (0, 0)
        created.inputConnections.return_value = created.outputConnections.return_value = ()
        created.comment.return_value = ''
        parent.children.return_value = [existing]
        parent.createNode.return_value = created
        category = parent.childTypeCategory.return_value
        category.name.return_value = 'Sop'
        category.nodeTypes.return_value = {'box': object()}
        client._desired_category_from_hint = lambda *_: category
        client._manual_mode_hint = lambda: ''
        nodes = {n.path(): n for n in (parent, existing, created)}
        host = Mock()
        host.node.side_effect = nodes.get
        panel = ToolResultMixin()
        panel._auto_optimize = False
        panel._agent_response = Mock()
        panel._pending_ops = []
        panel._batch_bar = Mock()
        panel._batch_count_label = Mock()
        for method in ('_navigate_to_node', '_refresh_node_context', '_collect_node_paths_from_tool',
                       '_show_toast', '_scroll_agent_to_bottom'):
            setattr(panel, method, Mock())
        panel._emit_node_operation = Mock(side_effect=panel._on_add_node_operation)
        card = Mock(_decided=False)
        card.mark_undone.side_effect = lambda: setattr(card, '_decided', True)
        args = {'nodes': [{'type': 'box'}], 'parent_path': parent.path()}
        with patch.dict(sys.modules, hou=host), patch('houdini_agent.utils.mcp.client.hou', host), \
                patch('houdini_agent.utils.mcp.hou_core.layout_nodes'), \
                patch('houdini_agent.ui.tool_result_mixin.invoke_on_main') as display, \
                patch('houdini_agent.ui.tool_result_mixin.NodeOperationLabel', return_value=card) as label:
            dry = client._tool_create_nodes_batch(dict(args, dry_run=True))
            self.assertTrue(dry['success'], dry)
            self.assertIn(parent.path(), dry['result'])
            self.assertNotIn('_undo_snapshot', dry)
            dry['_node_changes'] = {'created': [{'path': parent.path()}]}
            panel._add_tool_result('create_nodes_batch', dry)
            panel._on_add_node_operation('create_nodes_batch', dry)
            panel._undo_all_ops()
            panel._emit_node_operation.assert_not_called()
            label.assert_not_called()
            display.assert_called_once()
            parent.createNode.assert_not_called()

            applied = client._tool_create_nodes_batch(dict(args, expected_plan=dry['plan_hash']))
            self.assertTrue(applied['success'], applied)
            self.assertEqual(applied['_undo_snapshot']['created_nodes'],
                             [{'path': created.path(), 'session_id': 17}])
            panel._add_tool_result('create_nodes_batch', applied)
            label.assert_called_once_with('create', 1, [created.path()])
            # 同路径出现新节点：本次不能碰它，也不能把卡片显示为已撤销。
            other = Mock()
            other.sessionId.return_value = 24
            nodes[created.path()] = other
            panel._undo_all_ops()
            other.destroy.assert_not_called()
            card.mark_undone.assert_not_called()
            self.assertEqual(len(panel._pending_ops), 1)
            nodes[created.path()] = created
            created.comment.return_value = 'manual edit'
            panel._undo_all_ops()
            created.destroy.assert_not_called()
            card.mark_undone.assert_not_called()
            created.comment.return_value = ''
            created.children.return_value = (existing,)
            panel._undo_all_ops()
            created.destroy.assert_not_called()
            card.mark_undone.assert_not_called()
            created.children.return_value = ()
            panel._undo_all_ops()
            created.destroy.assert_called_once_with()
            card.mark_undone.assert_called_once_with()
            self.assertEqual(panel._pending_ops, [])
            existing.destroy.assert_not_called()
            parent.destroy.assert_not_called()

    def test_batch_undo_retries_only_remaining_nodes_after_a_locked_node(self):
        import sys
        from tests.test_import_smoke import _install_qt_stubs
        _install_qt_stubs()
        from houdini_agent.ui.tool_result_mixin import ToolResultMixin
        panel = ToolResultMixin()
        panel._refresh_node_context = panel._show_toast = Mock()
        card = Mock(_decided=False)
        paths = ['/obj/geo1/a', '/obj/geo1/b']
        nodes = {path: Mock() for path in paths}
        host = Mock()
        host.node.side_effect = nodes.get
        for index, path in enumerate(paths):
            nodes[path].sessionId.return_value = index
            nodes[path].children.return_value = ()
            nodes[path].parms.return_value = ()
            nodes[path].position.return_value = (0, 0)
            nodes[path].inputConnections.return_value = nodes[path].outputConnections.return_value = ()
        a, b = [nodes[path] for path in paths]
        a.destroy.side_effect = RuntimeError('locked')
        b.destroy.side_effect = lambda: nodes.pop(paths[1])
        snapshot = {'created_nodes': [{'path': path, 'session_id': i} for i, path in enumerate(paths)]}
        from houdini_agent.utils.undo_guard import creation_state
        snapshot.update(batch_ids=[0, 1], batch_states={p: creation_state(n) for p, n in nodes.items()})
        with patch.dict(sys.modules, hou=host):
            self.assertFalse(panel._undo_operation_card(card, 'create', paths, snapshot))
            self.assertEqual(snapshot['created_nodes'], [{'path': paths[0], 'session_id': 0}])
            card.mark_undone.assert_not_called()
            a.destroy.side_effect = lambda: nodes.pop(paths[0])
            self.assertTrue(panel._undo_operation_card(card, 'create', paths, snapshot))
            card.mark_undone.assert_called_once_with()
            b.destroy.assert_called_once_with()
            self.assertEqual(nodes, {})

    def test_create_nodes_batch_plan_hash_guard(self):
        client = object.__new__(HoudiniMCP)
        client.create_network = lambda plan: (True, "ok")

        plan_args = {
            "parent_path": "/stage",
            "nodes": [{"id": "a", "type": "null"}],
            "connections": [],
        }
        dry = HoudiniMCP._tool_create_nodes_batch(client, dict(plan_args, dry_run=True))
        self.assertTrue(dry["success"])
        self.assertIn("plan_hash", dry)

        # 哈希一致 → 放行
        matched = HoudiniMCP._tool_create_nodes_batch(
            client, dict(plan_args, expected_plan=dry["plan_hash"])
        )
        self.assertTrue(matched["success"])

        # 哈希失配 → 零写入拒绝
        calls = []
        client.create_network = lambda plan: calls.append(plan) or (True, "ok")
        mismatched = HoudiniMCP._tool_create_nodes_batch(
            client, dict(plan_args, expected_plan="deadbeefdeadbeef")
        )
        self.assertFalse(mismatched["success"])
        self.assertIn("plan mismatch", mismatched["error"])
        self.assertEqual(calls, [])

    def test_create_node_returns_actual_path_and_type_verification(self):
        client = object.__new__(HoudiniMCP)
        parent = _Node("/obj/project", "geo")
        created = _Node("/obj/project/box1", "box")

        def create_node(*args):
            parent._children = [created]
            return True, "ok"

        client.create_node = create_node
        hou = type("Hou", (), {"node": staticmethod(lambda path: parent if path == parent.path() else None)})()

        with patch("houdini_agent.utils.mcp.client.hou", hou):
            result = HoudiniMCP._tool_create_node(client, {
                "node_type": "box", "parent_path": parent.path(),
            })

        self.assertEqual(result["verification"], {
            "status": "verified",
            "node_path": created.path(),
            "node_type": "box",
            "parent_path": parent.path(),
        })

    def test_set_parameter_returns_actual_value_verification(self):
        client = object.__new__(HoudiniMCP)
        client.set_parameter = lambda *args: (
            True,
            "ok",
            {"old_value": 1, "new_value": 2, "node_path": "/obj/project/box1", "param_name": "scale"},
        )

        result = HoudiniMCP._tool_set_node_parameter(client, {
            "node_path": "/obj/project/box1", "param_name": "scale", "value": 2,
        })

        self.assertEqual(result["verification"], {
            "status": "verified",
            "node_path": "/obj/project/box1",
            "param_name": "scale",
            "actual_value": 2,
        })

    def test_connect_nodes_returns_verified_endpoints(self):
        client = object.__new__(HoudiniMCP)
        source = _Node("/obj/project/source")
        target = _Node("/obj/project/target")
        target._inputs[1] = source
        client.connect_nodes = lambda *args: (True, "ok")
        hou = type("Hou", (), {"node": staticmethod(lambda path: {
            source.path(): source, target.path(): target,
        }.get(path))})()

        with patch("houdini_agent.utils.mcp.client.hou", hou):
            result = HoudiniMCP._tool_connect_nodes(client, {
                "from_path": source.path(), "to_path": target.path(), "input_index": 1,
            })

        self.assertEqual(result["verification"]["status"], "verified")
        self.assertEqual(result["verification"]["input_index"], 1)

    def test_successful_write_with_failed_readback_is_applied_unknown(self):
        client = object.__new__(HoudiniMCP)
        client.connect_nodes = lambda *args: (True, "ok")
        hou = type("Hou", (), {"node": staticmethod(lambda path: None)})()

        with patch("houdini_agent.utils.mcp.client.hou", hou):
            result = HoudiniMCP._tool_connect_nodes(client, {
                "from_path": "/obj/project/source", "to_path": "/obj/project/target",
            })

        self.assertTrue(result["success"])
        self.assertEqual(result["verification"]["status"], "applied_unknown")

    def test_layout_nodes_verification_reads_back_actual_positions(self):
        client = object.__new__(HoudiniMCP)
        node = _Node("/obj/project/source")
        node._position = (9.0, 9.0)
        parent = _Node("/obj/project")
        hou = type("Hou", (), {"node": staticmethod(lambda path: {
            parent.path(): parent, node.path(): node,
        }.get(path))})()

        with patch("houdini_agent.utils.mcp.client.hou", hou), patch(
            "houdini_agent.utils.mcp.hou_core.layout_nodes",
            return_value=(True, "ok", [{
                "name": "source", "path": node.path(), "x": 1.0, "y": 2.0,
            }]),
        ):
            result = HoudiniMCP._tool_layout_nodes(client, {
                "network_path": parent.path(), "node_paths": [node.path()],
            })

        self.assertTrue(result["success"])
        self.assertEqual(result["verification"]["status"], "applied_unknown")
        self.assertEqual(result["verification"]["mismatched_paths"], [node.path()])


if __name__ == "__main__":
    unittest.main()