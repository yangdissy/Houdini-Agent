# -*- coding: utf-8 -*-
"""Harness V2 policy tests."""

import unittest
import json
import tempfile
from pathlib import Path

from houdini_agent.core.harness_engine import (
    GovernedToolExecutor,
    HarnessToolPolicyEngine,
    ToolArgumentValidator,
    build_tool_retry_key,
    sanitize_tool_result,
)
from houdini_agent.core.harness_policy_config import (
    CODE_EXEC_TOOLS,
    DESTRUCTIVE_TOOLS,
    HIGH_RISK_TOOLS,
    SCENE_MUTATION_TOOLS,
)
from houdini_agent.utils.tool_registry import ToolRegistry


def _core_registry():
    registry = ToolRegistry()
    required = {
        "execute_python": ["code"], "execute_shell": ["command"],
        "run_skill": ["skill_name", "params"],
        "remember_memory": ["content"], "get_node_parameters": ["node_path"],
        "get_parameter_schema": ["node_path"], "inspect_node": ["node_path"],
        "get_geometry_summary": ["node_path"], "temporary_auto_validate_geometry": ["node_path"],
        "connect_nodes": ["from_path", "to_path"], "suggest_connection": ["from_path", "to_path"],
        "create_named_null": ["name"], "cook_node": ["node_path"],
        "cook_sample_frames": ["node_path", "frames"],
        "delete_node": ["node_path"],
        "get_node_connections": ["node_path"], "set_update_mode": ["mode"],
        "upsert_spare_parameter": ["node_path", "name", "label", "parameter_type"],
    }
    optional_path_properties = {
        "find_nodes": ["root_path"], "get_scene_snapshot": ["root_path"],
        "create_named_null": ["parent_path"], "save_hip": ["file_path"],
        "get_network_structure": ["network_path"],
    }
    tool_names = set(required) | set(optional_path_properties)
    for name in tool_names:
        property_names = set(required.get(name, [])) | set(optional_path_properties.get(name, []))
        schema = {
            "type": "function",
            "function": {
                "name": name,
                "description": name,
                "parameters": {
                    "type": "object",
                    "properties": {
                        key: ({"type": "array", "items": {"type": "number"}}
                              if key == "frames" else {"type": "string"})
                        for key in property_names
                    },
                    "required": required.get(name, []),
                },
            },
        }
        registry.register(
            name,
            schema,
            modes={"agent", "ask", "plan_executing"},
            risk_level="high" if name in HIGH_RISK_TOOLS else "normal",
            requires_confirmation=name in ((SCENE_MUTATION_TOOLS - {"execute_python"}) | HIGH_RISK_TOOLS | {"run_skill", "set_update_mode"}),
            path_kinds={
                key: "file" if key in {"file_path", "output_path"} else "node"
                for key in property_names
                if key.endswith("_path") or key in {"path", "file_path", "output_path"}
            },
        )
    return registry


class HarnessPolicyConfigTest(unittest.TestCase):
    def test_unknown_tool_reference_invalidates_registered_policy(self):
        from houdini_agent.core.harness_policy_config import load_security_policy

        source = Path(__file__).resolve().parents[1] / "config" / "security_policy.json"
        data = json.loads(source.read_text(encoding="utf-8"))
        data["tool_policy"]["risk_overrides"]["misspelled_tool"] = "high"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "policy.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            registry = ToolRegistry(policy=load_security_policy(path))
        self.assertFalse(registry.validate_policy_references())
        engine = HarnessToolPolicyEngine(get_tool_meta=registry.get_meta)
        decision = engine.decide("get_network_structure", {"network_path": "/obj"}, {"mode": "agent"})
        self.assertEqual(decision.action, "deny")
        self.assertIn("policy_unavailable", decision.matched_rules)

    def test_malformed_policy_shapes_and_rules_fail_closed(self):
        from houdini_agent.core.harness_policy_config import load_security_policy

        source = Path(__file__).resolve().parents[1] / "config" / "security_policy.json"
        data = json.loads(source.read_text(encoding="utf-8"))
        invalid_action = json.loads(json.dumps(data))
        invalid_action["tool_policy"]["confirmation_rules"][0]["action"] = "execute"
        invalid_regex = json.loads(json.dumps(data))
        invalid_regex["tool_policy"]["python_dangerous_patterns"][0][0] = "["
        for payload in (None, [], {}, invalid_action, invalid_regex):
            with self.subTest(payload=type(payload).__name__), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "policy.json"
                path.write_text(json.dumps(payload), encoding="utf-8")
                policy = load_security_policy(path)
                self.assertEqual(policy.error, "policy_unavailable")

    def test_invalid_policy_denies_even_readonly_tools(self):
        from houdini_agent.core.harness_policy_config import load_security_policy

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "policy.json"
            path.write_text('{"broken": true}', encoding="utf-8")
            policy = load_security_policy(path)
        engine = HarnessToolPolicyEngine(policy=policy)

        decision = engine.decide("get_network_structure", {"network_path": "/obj"}, {"mode": "agent"})

        self.assertEqual(decision.action, "deny")
        self.assertIn("policy_unavailable", decision.matched_rules)

    def test_declarative_risk_override_changes_registered_tool(self):
        from houdini_agent.core.harness_policy_config import load_security_policy

        source = Path(__file__).resolve().parents[1] / "config" / "security_policy.json"
        data = json.loads(source.read_text(encoding="utf-8"))
        data["tool_policy"]["risk_overrides"]["create_node"] = "high"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "policy.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            policy = load_security_policy(path)
        registry = ToolRegistry(policy=policy)
        registry.register_core_tools([{
            "type": "function", "function": {"name": "create_node", "parameters": {}},
        }])

        self.assertEqual(registry.get_meta("create_node").risk_level, "high")
        self.assertNotEqual(policy.version, "unavailable")

    def test_cook_sample_frames_respects_step_confirmation(self):
        registry = _core_registry()
        engine = HarnessToolPolicyEngine(get_tool_meta=registry.get_meta)
        args = {"node_path": "/obj/geo1/OUT", "frames": [1.0, 2.0]}

        for mode in ("agent", "plan", "plan_executing"):
            context = {"mode": mode, "confirmed": False, "confirm_mode": True}
            pending = engine.decide("cook_sample_frames", args, context)
            self.assertEqual(pending.action, "ask")
            self.assertIn("wait patiently", pending.reason)
            for override in ({"confirmed": True}, {"confirm_mode": False}):
                self.assertEqual(engine.decide("cook_sample_frames", args, dict(context, **override)).action, "allow")

    def test_declarative_argument_rule_controls_actual_decision(self):
        from houdini_agent.core.harness_policy_config import load_security_policy

        source = Path(__file__).resolve().parents[1] / "config" / "security_policy.json"
        data = json.loads(source.read_text(encoding="utf-8"))
        for rule in data["tool_policy"]["confirmation_rules"]:
            if rule["id"] == "cook_force_confirmation":
                rule["action"] = "deny"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "policy.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            policy = load_security_policy(path)
        engine = HarnessToolPolicyEngine(policy=policy, get_tool_meta=_core_registry().get_meta)

        decision = engine.decide("cook_node", {"node_path": "/obj/geo1", "force": True}, {"mode": "agent"})

        self.assertEqual(decision.action, "deny")
        self.assertEqual(decision.matched_rules, ["cook_force_confirmation"])

    def test_high_risk_groups_are_confirmed(self):
        self.assertTrue(DESTRUCTIVE_TOOLS <= HIGH_RISK_TOOLS)
        self.assertTrue(CODE_EXEC_TOOLS <= HIGH_RISK_TOOLS)
        registry = _core_registry()
        self.assertEqual(registry.get_meta("execute_python").risk_level, "high")
        self.assertTrue(registry.get_meta("execute_python").requires_confirmation)
        self.assertTrue(registry.get_meta("save_hip").requires_confirmation)

    def test_scene_mutations_are_confirmed_but_not_all_high_risk(self):
        registry = _core_registry()
        self.assertTrue(registry.get_meta("connect_nodes").requires_confirmation)
        self.assertIn("create_node", SCENE_MUTATION_TOOLS)
        self.assertNotIn("create_node", HIGH_RISK_TOOLS)

    def test_registry_metadata_cannot_reduce_harness_policy_sets(self):
        from houdini_agent.utils.tool_registry import ToolRegistry

        schema = {
            "type": "function",
            "function": {"name": "plugin_probe", "description": "probe", "parameters": {}},
        }
        registry = ToolRegistry()
        registry.register(
            "plugin_probe", schema, source="plugin", plugin_name="policy-test",
            modes={"ask", "agent"}, risk_level="low", mutating=False, undo=False,
        )

        self.assertTrue(registry.get_meta("plugin_probe").requires_confirmation)
        self.assertIn("execute_shell", HIGH_RISK_TOOLS)


class HarnessToolPolicyEngineTest(unittest.TestCase):
    def setUp(self):
        self.registry = _core_registry()
        self.policy = HarnessToolPolicyEngine(get_tool_meta=self.registry.get_meta)

    @staticmethod
    def _high_risk_args(tool_name):
        return {
            "delete_node": {"node_path": "/obj/nonexistent"},
            "execute_python": {"code": "print(1)"},
            "execute_shell": {"command": "echo test"},
            "save_hip": {},
        }[tool_name]

    def test_unknown_tool_fails_closed(self):
        decision = self.policy.decide("unknown_tool", {}, {"mode": "agent"})
        self.assertEqual(decision.action, "deny")
        self.assertIn("metadata unavailable", decision.reason)

    def test_ask_mode_denies_high_risk_tools(self):
        decision = self.policy.decide("execute_python", {"code": "print(1)"}, {"mode": "ask"})
        self.assertEqual(decision.action, "deny")
        self.assertIn("Ask mode", decision.reason)

    def test_ask_mode_allows_confirmed_high_risk_tool(self):
        decision = self.policy.decide(
            "execute_shell",
            {"command": "dir"},
            {"mode": "ask", "confirmed": True},
        )
        self.assertEqual(decision.action, "allow")

    def test_confirmed_high_risk_tool_reaches_execution(self):
        calls = []
        owner = GovernedToolExecutor(
            self.policy,
            lambda name, args, confirmed: calls.append((name, args, confirmed)) or {"success": True},
            confirm=lambda name, args: True,
            audit=lambda record: None,
        )

        result = owner.execute(
            "execute_shell",
            {"command": "dir"},
            {"mode": "agent", "confirm_mode": True},
        )

        self.assertTrue(result["success"])
        self.assertEqual(calls, [("execute_shell", {"command": "dir"}, True)])

    def test_all_high_risk_tools_execute_after_user_confirmation(self):
        calls = []
        confirmations = []
        owner = GovernedToolExecutor(
            self.policy,
            lambda name, args, confirmed: calls.append((name, args, confirmed)) or {"success": True},
            confirm=lambda name, args: confirmations.append(name) or True,
            audit=lambda record: None,
        )

        for tool_name in sorted(HIGH_RISK_TOOLS):
            result = owner.execute(
                tool_name,
                self._high_risk_args(tool_name),
                {"mode": "agent", "confirm_mode": True},
            )
            self.assertTrue(result["success"], tool_name)

        self.assertEqual(confirmations, sorted(HIGH_RISK_TOOLS))
        self.assertEqual([name for name, _args, _confirmed in calls], sorted(HIGH_RISK_TOOLS))
        self.assertTrue(all(confirmed for _name, _args, confirmed in calls))

    def test_direct_mode_keeps_destructive_confirmations(self):
        calls = []
        confirmations = []
        owner = GovernedToolExecutor(
            self.policy,
            lambda name, args, confirmed: calls.append((name, args, confirmed)) or {"success": True},
            confirm=lambda name, args: confirmations.append(name) or True,
            audit=lambda record: None,
        )

        for tool_name in sorted(HIGH_RISK_TOOLS):
            result = owner.execute(
                tool_name,
                self._high_risk_args(tool_name),
                {"mode": "agent", "confirm_mode": False},
            )
            self.assertTrue(result["success"], tool_name)

        self.assertEqual(confirmations, ["delete_node", "save_hip"])
        self.assertEqual([name for name, _args, _confirmed in calls], sorted(HIGH_RISK_TOOLS))
        self.assertTrue(all(confirmed == (name in confirmations) for name, _, confirmed in calls))

    def test_cancelled_high_risk_tool_does_not_execute(self):
        calls = []
        owner = GovernedToolExecutor(
            self.policy,
            lambda name, args, confirmed: calls.append((name, args, confirmed)) or {"success": True},
            confirm=lambda name, args: False,
            audit=lambda record: None,
        )

        result = owner.execute(
            "execute_shell",
            {"command": "dir"},
            {"mode": "agent", "confirm_mode": True},
        )

        self.assertFalse(result["success"])
        self.assertEqual(calls, [])

    def test_confirmed_force_cook_reaches_execution_once(self):
        calls = []
        confirmations = []
        owner = GovernedToolExecutor(
            self.policy,
            lambda name, args, confirmed: calls.append((name, args, confirmed)) or {"success": True},
            confirm=lambda name, args: confirmations.append((name, args)) or True,
            audit=lambda record: None,
        )

        result = owner.execute(
            "cook_node",
            {"node_path": "/obj/geo1/OUT", "force": True},
            {"mode": "agent", "confirm_mode": True},
        )

        self.assertTrue(result["success"])
        self.assertEqual(len(confirmations), 1)
        self.assertEqual(calls, [(
            "cook_node",
            {"node_path": "/obj/geo1/OUT", "force": True},
            True,
        )])

    def test_direct_mode_review_boundaries(self):
        ctx = {"mode": "agent", "confirm_mode": False}
        with tempfile.TemporaryDirectory() as directory:
            shot = Path(directory) / "shot.hip"
            shot.touch()
            for destination in (str(shot), str(shot.with_suffix("")), "$HIP/shot.hip", ""):
                args = {"file_path": destination}
                self.assertEqual(self.policy.decide("save_hip", args, ctx).action, "ask")
                self.assertEqual(self.policy.decide("save_hip", args, dict(ctx, confirmed=True)).action, "allow")
            args = {"file_path": str(Path(directory) / "new.hip")}
            self.assertEqual(self.policy.decide("save_hip", args, ctx).action, "allow")
        for code in ("rop.render()", "farm.submitJob(job)", "out.saveToFile(path)",
                     "hou.hipFile.save()", "node.destroy()", "parm.pressButton()", "node.cook(force=True)"):
            self.assertEqual(self.policy.decide("execute_python", {"code": code}, ctx).action, "ask", code)
        for code in ("node.setInput(0, src)", "geo.createNode('null')", "node.parm('tx').set(3)"):
            self.assertEqual(self.policy.decide("execute_python", {"code": code}, ctx).action, "allow")
        self.assertEqual(self.policy.decide("execute_shell", {"command": "echo hello > frame.txt"}, ctx).action, "ask")
        for low in (True, False):
            decision = self.policy.decide("cook_node", {"node_path": "/obj/OUT"},
                                          dict(ctx, cook_preflight=lambda path: low))
            self.assertEqual(decision.action, "allow" if low else "ask")

    def test_cancelled_force_cook_does_not_execute(self):
        calls = []
        owner = GovernedToolExecutor(
            self.policy,
            lambda name, args, confirmed: calls.append((name, args, confirmed)) or {"success": True},
            confirm=lambda name, args: False,
            audit=lambda record: None,
        )

        result = owner.execute(
            "cook_node",
            {"node_path": "/obj/geo1/OUT", "force": True},
            {"mode": "agent", "confirm_mode": False},
        )

        self.assertFalse(result["success"])
        self.assertEqual(calls, [])

    def test_agent_mode_allows_high_risk_without_confirm_mode(self):
        decision = self.policy.decide("execute_shell", {"command": "dir"}, {"mode": "agent"})
        self.assertEqual(decision.action, "allow")

    def test_agent_mode_allows_execute_python_without_confirm_mode(self):
        decision = self.policy.decide(
            "execute_python",
            {"code": "print(1)"},
            {"mode": "agent", "confirm_mode": False, "plan_phase": "completed"},
        )
        self.assertEqual(decision.action, "allow")

    def test_agent_mode_allows_spare_parameter_without_confirm_mode(self):
        decision = self.policy.decide(
            "upsert_spare_parameter",
            {
                "node_path": "/obj/geo1/CTRL",
                "name": "flower_open",
                "label": "花开",
                "parameter_type": "float",
            },
            {"mode": "agent", "confirm_mode": False},
        )

        self.assertEqual(decision.action, "allow")

    def test_confirm_mode_asks_for_high_risk_tool(self):
        decision = self.policy.decide(
            "execute_shell",
            {"command": "dir"},
            {"mode": "agent", "confirm_mode": True},
        )
        self.assertEqual(decision.action, "ask")
        self.assertIn("requires confirmation", decision.reason)
        self.assertGreater(decision.risk_score, 0.0)
        self.assertIn("high_risk_confirmation", decision.matched_rules)
        self.assertEqual(decision.required_control, "confirm")

    def test_plan_executing_mode_uses_confirmation_policy(self):
        decision = self.policy.decide(
            "execute_shell",
            {"command": "dir"},
            {"mode": "plan_executing", "confirm_mode": True},
        )
        self.assertEqual(decision.action, "ask")

    def test_install_houdini_skill_requires_confirmation_for_write_actions(self):
        preview = self.policy.decide(
            "run_skill",
            {
                "skill_name": "install_houdini_skill",
                "params": {"skill_source": "source", "mode": "preview"},
            },
            {"mode": "agent", "confirm_mode": True},
        )
        self.assertEqual(preview.action, "allow")

        for params in (
            {"skill_source": "source", "mode": "install"},
            {"action": "activate", "skill_name": "user_quality_check"},
        ):
            decision = self.policy.decide(
                "run_skill",
                {"skill_name": "install_houdini_skill", "params": params},
                {"mode": "agent", "confirm_mode": False},
            )
            self.assertEqual(decision.action, "ask")
            self.assertIn("controlled_skill_write_confirmation", decision.matched_rules)
            self.assertEqual(decision.required_control, "confirm")

        other_skill = self.policy.decide(
            "run_skill",
            {"skill_name": "setup_project", "params": {}},
            {"mode": "agent", "confirm_mode": True},
        )
        self.assertEqual(other_skill.action, "ask")

        invalid_mode = self.policy.decide(
            "run_skill",
            {"skill_name": "install_houdini_skill", "params": {"mode": "overwrite"}},
            {"mode": "agent", "confirm_mode": True},
        )
        self.assertEqual(invalid_mode.action, "ask")

    def test_remember_memory_requires_review_after_intent(self):
        context = {"mode": "agent", "user_message": "记住：以后都用中文回答"}
        decision = self.policy.decide("remember_memory", {"content": "用中文回答"}, context)
        self.assertEqual(decision.action, "ask")
        self.assertIn("explicit_memory_review", decision.matched_rules)
        self.assertEqual(decision.required_control, "confirm")

    def test_remember_memory_still_denied_in_ask_mode(self):
        context = {"mode": "ask", "user_message": "记住：以后都用中文回答"}
        decision = self.policy.decide("remember_memory", {"content": "用中文回答"}, context)
        self.assertEqual(decision.action, "deny")

    def test_remember_memory_still_denied_without_intent(self):
        context = {"mode": "agent", "user_message": "帮我查一下这个节点"}
        decision = self.policy.decide("remember_memory", {"content": "用中文回答"}, context)
        self.assertEqual(decision.action, "deny")

    def test_execute_tools_require_code_or_command(self):
        missing_code = self.policy.decide("execute_python", {}, {"mode": "agent"})
        self.assertEqual(missing_code.action, "deny")
        self.assertIn("code", missing_code.reason)

        missing_command = self.policy.decide("execute_shell", {}, {"mode": "agent"})
        self.assertEqual(missing_command.action, "deny")
        self.assertIn("command", missing_command.reason)

    def test_temporary_auto_validate_requires_node_path_and_is_allowed(self):
        missing_target = self.policy.decide("temporary_auto_validate_geometry", {}, {"mode": "agent"})
        self.assertEqual(missing_target.action, "deny")
        self.assertIn("node_path", missing_target.reason)

        decision = self.policy.decide(
            "temporary_auto_validate_geometry",
            {"node_path": "/obj/geo1/OUT"},
            {"mode": "agent", "confirm_mode": True},
        )
        self.assertEqual(decision.action, "allow")

    def test_set_update_mode_requires_mode_and_confirm_mode_asks(self):
        missing_mode = self.policy.decide("set_update_mode", {}, {"mode": "agent"})
        self.assertEqual(missing_mode.action, "deny")
        self.assertIn("mode", missing_mode.reason)

        decision = self.policy.decide(
            "set_update_mode",
            {"mode": "auto"},
            {"mode": "agent", "confirm_mode": True},
        )
        self.assertEqual(decision.action, "ask")
        self.assertIn("persistent", decision.reason)

    # ---- Ownership：修改非本 session agent 创建节点的风险信号 ----

    def test_agent_created_node_mutation_has_no_foreign_factor(self):
        context = {
            "mode": "agent",
            "confirm_mode": False,
            "agent_created_paths": frozenset({"/obj/geo1/box1"}),
        }
        decision = self.policy.decide("delete_node", {"node_path": "/obj/geo1/box1"}, context)
        self.assertEqual(decision.action, "allow")
        self.assertNotIn("foreign_node_mutation", decision.matched_rules)

    def test_foreign_node_deletion_direct_execute_asks_with_factor(self):
        context = {
            "mode": "agent",
            "confirm_mode": False,
            "agent_created_paths": frozenset({"/obj/geo1/box1"}),
        }
        decision = self.policy.decide("delete_node", {"node_path": "/obj/geo1/user_node"}, context)
        self.assertEqual(decision.action, "ask")
        self.assertIn("foreign_node_mutation", decision.matched_rules)
        self.assertIn("/obj/geo1/user_node", decision.reason)
        self.assertGreaterEqual(decision.risk_score, 0.4)

    def test_foreign_node_mutation_confirm_mode_asks(self):
        context = {
            "mode": "agent",
            "confirm_mode": True,
            "agent_created_paths": frozenset({"/obj/geo1/box1"}),
        }
        decision = self.policy.decide("delete_node", {"node_path": "/obj/geo1/user_node"}, context)
        self.assertEqual(decision.action, "ask")
        self.assertIn("foreign_node_mutation", decision.matched_rules)
        self.assertEqual(decision.required_control, "confirm")
        self.assertIn("/obj/geo1/user_node", decision.reason)

    def test_delete_requires_confirmation_without_created_paths(self):
        decision = self.policy.decide(
            "delete_node",
            {"node_path": "/obj/geo1/user_node"},
            {"mode": "agent", "confirm_mode": False},
        )
        self.assertEqual(decision.action, "ask")
        self.assertNotIn("foreign_node_mutation", decision.matched_rules)

    def test_foreign_check_skips_creation_tools(self):
        context = {
            "mode": "agent",
            "confirm_mode": False,
            "agent_created_paths": frozenset({"/obj/geo1/box1"}),
        }
        decision = self.policy.decide(
            "create_named_null",
            {"name": "OUT", "parent_path": "/obj/geo1"},
            context,
        )
        self.assertEqual(decision.action, "allow")
        self.assertNotIn("foreign_node_mutation", decision.matched_rules)

    def test_sensitive_argument_key_is_denied(self):
        decision = self.policy.decide(
            "execute_shell",
            {"command": "echo ok", "api_key": "sk-test-secret-value"},
            {"mode": "agent"},
        )
        self.assertEqual(decision.action, "deny")
        self.assertIn("sensitive argument", decision.reason)

    def test_sensitive_value_pattern_is_denied(self):
        decision = self.policy.decide(
            "execute_python",
            {"code": "token = 'abc12345678901234567890'\nprint('ok')"},
            {"mode": "agent"},
        )
        self.assertEqual(decision.action, "deny")
        self.assertIn("sensitive value", decision.reason)

    def test_dangerous_python_is_denied(self):
        decision = self.policy.decide(
            "execute_python",
            {"code": "import shutil\nshutil.rmtree('C:/tmp/demo')"},
            {"mode": "agent"},
        )
        self.assertEqual(decision.action, "deny")
        self.assertIn("dangerous Python", decision.reason)

    def test_dangerous_shell_is_denied(self):
        decision = self.policy.decide(
            "execute_shell",
            {"command": "Remove-Item C:/tmp/demo -Recurse"},
            {"mode": "agent"},
        )
        self.assertEqual(decision.action, "deny")
        self.assertIn("dangerous shell", decision.reason)
        self.assertIn("dangerous_shell", decision.matched_rules)
        self.assertEqual(decision.required_control, "deny")

    def test_remember_memory_requires_explicit_save_intent(self):
        denied = self.policy.decide(
            "remember_memory",
            {"content": "始终使用中文回答"},
            {"mode": "agent", "user_message": "你还记得我的偏好吗"},
        )
        self.assertEqual(denied.action, "deny")

        # intent 通过后经用户确认（ask）才允许写入，不再直接 allow
        ask = self.policy.decide(
            "remember_memory",
            {"content": "始终使用中文回答"},
            {"mode": "agent", "user_message": "请记住始终使用中文回答"},
        )
        self.assertEqual(ask.action, "ask")
        self.assertIn("explicit_memory_review", ask.matched_rules)

    def test_remember_memory_is_limited_to_one_call_per_request(self):
        decision = self.policy.decide(
            "remember_memory",
            {"content": "始终使用中文回答"},
            {
                "mode": "agent",
                "user_message": "请记住始终使用中文回答",
                "remember_memory_calls": 1,
            },
        )
        self.assertEqual(decision.action, "deny")
        self.assertIn("one call", decision.reason)

    def test_path_traversal_is_denied(self):
        decision = self.policy.decide(
            "get_node_parameters",
            {"node_path": "/obj/../out"},
            {"mode": "agent"},
        )
        self.assertEqual(decision.action, "deny")
        self.assertIn("path traversal", decision.reason)

    def test_unsupported_houdini_root_is_denied(self):
        decision = self.policy.decide(
            "get_node_parameters",
            {"node_path": "/etc/passwd"},
            {"mode": "agent"},
        )
        self.assertEqual(decision.action, "deny")
        self.assertIn("unsupported Houdini path root", decision.reason)

    def test_missing_node_path_is_denied(self):
        decision = self.policy.decide("get_node_parameters", {}, {"mode": "agent"})
        self.assertEqual(decision.action, "deny")
        self.assertIn("node_path", decision.reason)

    def test_new_readonly_tools_validate_houdini_paths(self):
        missing_schema_path = self.policy.decide("get_parameter_schema", {}, {"mode": "agent"})
        self.assertEqual(missing_schema_path.action, "deny")
        self.assertIn("node_path", missing_schema_path.reason)

        missing_inspect_path = self.policy.decide("inspect_node", {}, {"mode": "agent"})
        self.assertEqual(missing_inspect_path.action, "deny")
        self.assertIn("node_path", missing_inspect_path.reason)

        missing_connections_path = self.policy.decide("get_node_connections", {}, {"mode": "agent"})
        self.assertEqual(missing_connections_path.action, "deny")
        self.assertIn("node_path", missing_connections_path.reason)

        missing_geo_path = self.policy.decide("get_geometry_summary", {}, {"mode": "agent"})
        self.assertEqual(missing_geo_path.action, "deny")
        self.assertIn("node_path", missing_geo_path.reason)

        bad_inspect_root = self.policy.decide("inspect_node", {"node_path": "/etc"}, {"mode": "agent"})
        self.assertEqual(bad_inspect_root.action, "deny")
        self.assertIn("unsupported Houdini path root", bad_inspect_root.reason)

        bad_connections_root = self.policy.decide("get_node_connections", {"node_path": "/etc"}, {"mode": "agent"})
        self.assertEqual(bad_connections_root.action, "deny")
        self.assertIn("unsupported Houdini path root", bad_connections_root.reason)

        bad_root = self.policy.decide("find_nodes", {"root_path": "/etc"}, {"mode": "agent"})
        self.assertEqual(bad_root.action, "deny")
        self.assertIn("unsupported Houdini path root", bad_root.reason)

        bad_snapshot_root = self.policy.decide("get_scene_snapshot", {"root_path": "/etc"}, {"mode": "agent"})
        self.assertEqual(bad_snapshot_root.action, "deny")
        self.assertIn("unsupported Houdini path root", bad_snapshot_root.reason)

    def test_connect_nodes_requires_from_and_to_paths(self):
        decision = self.policy.decide(
            "connect_nodes",
            {"from_path": "/obj/geo1/box1", "to_path": "/obj/geo1/null1"},
            {"mode": "agent"},
        )
        self.assertEqual(decision.action, "allow")

        missing_from = self.policy.decide(
            "connect_nodes",
            {"to_path": "/obj/geo1/null1"},
            {"mode": "agent"},
        )
        self.assertEqual(missing_from.action, "deny")
        self.assertIn("from_path", missing_from.reason)

        missing_to = self.policy.decide(
            "connect_nodes",
            {"from_path": "/obj/geo1/box1"},
            {"mode": "agent"},
        )
        self.assertEqual(missing_to.action, "deny")
        self.assertIn("to_path", missing_to.reason)

    def test_suggest_connection_requires_from_and_to_paths(self):
        decision = self.policy.decide(
            "suggest_connection",
            {"from_path": "/obj/geo1/box1", "to_path": "/obj/geo1/null1"},
            {"mode": "agent"},
        )
        self.assertEqual(decision.action, "allow")

        missing_from = self.policy.decide("suggest_connection", {"to_path": "/obj/geo1/null1"}, {"mode": "agent"})
        self.assertEqual(missing_from.action, "deny")
        self.assertIn("from_path", missing_from.reason)

        missing_to = self.policy.decide("suggest_connection", {"from_path": "/obj/geo1/box1"}, {"mode": "agent"})
        self.assertEqual(missing_to.action, "deny")
        self.assertIn("to_path", missing_to.reason)

    def test_create_named_null_requires_name(self):
        missing_name = self.policy.decide("create_named_null", {}, {"mode": "agent"})
        self.assertEqual(missing_name.action, "deny")
        self.assertIn("name", missing_name.reason)

        bad_parent = self.policy.decide("create_named_null", {"name": "OUT_TEST", "parent_path": "/etc"}, {"mode": "agent"})
        self.assertEqual(bad_parent.action, "deny")
        self.assertIn("unsupported Houdini path root", bad_parent.reason)

    def test_cook_node_requires_valid_node_path(self):
        missing_path = self.policy.decide("cook_node", {}, {"mode": "agent"})
        self.assertEqual(missing_path.action, "deny")
        self.assertIn("node_path", missing_path.reason)

        bad_root = self.policy.decide("cook_node", {"node_path": "/etc"}, {"mode": "agent"})
        self.assertEqual(bad_root.action, "deny")
        self.assertIn("unsupported Houdini path root", bad_root.reason)

    def test_cook_node_without_force_is_allowed_in_agent(self):
        decision = self.policy.decide(
            "cook_node",
            {"node_path": "/obj/geo1/OUT"},
            {"mode": "agent"},
        )
        self.assertEqual(decision.action, "allow")

    def test_cook_node_force_requires_confirmation(self):
        decision = self.policy.decide(
            "cook_node",
            {"node_path": "/obj/geo1/OUT", "force": True},
            {"mode": "agent"},
        )
        self.assertEqual(decision.action, "ask")
        self.assertIn("cook_node force", decision.reason)

    def test_node_paths_are_normalized(self):
        decision = self.policy.decide(
            "get_node_parameters",
            {"node_path": " //obj//geo1 "},
            {"mode": "agent"},
        )
        self.assertEqual(decision.action, "allow")
        self.assertEqual(decision.patched_args["node_path"], "/obj/geo1")

    def test_save_hip_path_gets_extension_retry(self):
        decision = self.policy.decide(
            "save_hip",
            {"file_path": "/tmp/shot_v001"},
            {"mode": "agent"},
        )
        self.assertEqual(decision.action, "retry")
        self.assertEqual(decision.patched_args["file_path"], "/tmp/shot_v001.hip")
        self.assertIn("retry_patch_output_extension", decision.matched_rules)

    def test_retry_key_is_stable_for_equal_args(self):
        left = build_tool_retry_key("set_node_parameter", {"b": 2, "a": 1})
        right = build_tool_retry_key("set_node_parameter", {"a": 1, "b": 2})
        self.assertEqual(left, right)


class ToolArgumentValidatorTest(unittest.TestCase):
    def setUp(self):
        self.registry = _core_registry()
        self.validator = ToolArgumentValidator(get_tool_meta=self.registry.get_meta)

    def test_required_and_path_facts_come_from_tool_meta(self):
        meta = self.registry.get_meta("get_node_parameters")
        self.assertEqual(meta.required_args(), ("node_path",))
        self.assertEqual(meta.path_kinds["node_path"], "node")

    def test_validator_normalizes_paths_and_reports_missing_args(self):
        result = self.validator.validate("get_node_parameters", {"node_path": " //obj//geo1 "})
        self.assertTrue(result.ok)
        self.assertEqual(result.args["node_path"], "/obj/geo1")

        missing = self.validator.validate("get_node_parameters", {})
        self.assertFalse(missing.ok)
        self.assertEqual(missing.issues[0].code, "missing_required_arg")

    def test_validator_normalizes_and_validates_node_path_arrays(self):
        schema = {
            "type": "function",
            "function": {
                "name": "node_path_array_probe",
                "description": "test",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "source_paths": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["source_paths"],
                },
            },
        }
        self.registry.register(
            "node_path_array_probe",
            schema,
            path_kinds={"source_paths": "node"},
            modes={"agent"},
        )

        result = self.validator.validate(
            "node_path_array_probe",
            {"source_paths": [" //obj//geo1/OUT ", "/obj/../out/rop1"]},
        )

        self.assertEqual(result.args["source_paths"][0], "/obj/geo1/OUT")
        self.assertFalse(result.ok)
        self.assertEqual(result.issues[0].code, "invalid_path")
        self.assertIn("source_paths[1]", result.issues[0].message)

    def test_validator_reports_sensitive_and_command_issues_structurally(self):
        result = self.validator.validate(
            "execute_shell",
            {"command": "Remove-Item C:/tmp/demo -Recurse", "token": "secret"},
        )

        codes = [issue.code for issue in result.issues]
        self.assertIn("sensitive_input", codes)
        self.assertIn("dangerous_shell", codes)


class HarnessToolOutputGuardrailTest(unittest.TestCase):
    def test_non_dict_result_becomes_error_contract(self):
        sanitized = sanitize_tool_result("plain text")
        self.assertFalse(sanitized["success"])
        self.assertIn("Invalid tool result type", sanitized["error"])

    def test_success_result_is_redacted_recursively(self):
        sanitized = sanitize_tool_result({
            "success": True,
            "result": "api_key=sk-testsecret1234567890",
            "metadata": {"token": "abc123456789"},
        })
        self.assertTrue(sanitized["success"])
        self.assertIn("[REDACTED]", sanitized["result"])
        self.assertEqual(sanitized["metadata"]["token"], "[REDACTED]")
        self.assertNotIn("sk-testsecret", str(sanitized))

    def test_failure_without_error_gets_error_message(self):
        sanitized = sanitize_tool_result({"success": False, "result": "failed with password=abc123"})
        self.assertFalse(sanitized["success"])
        self.assertIn("[REDACTED]", sanitized["error"])


if __name__ == "__main__":
    unittest.main()