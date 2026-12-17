# -*- coding: utf-8 -*-
"""Execution-order and barrier regressions for streaming tool calls."""

import unittest

from houdini_agent.core.streaming_tool_executor import StreamingToolExecutor
from houdini_agent.utils.tool_registry import ToolRegistry


def _call(index, name, args=None):
    return ("call_%s" % index, name, args or {}, {})


class StreamingToolExecutorBarrierTest(unittest.TestCase):
    def test_parameter_group_reports_each_slot_and_stops_before_dispatch(self):
        for failure in (None, 0, 2, 4):
            with self.subTest(failure=failure):
                seen = []

                def execute(name, args):
                    value = args['value']
                    seen.append(value)
                    if value == failure:
                        raise RuntimeError('locked')
                    return {'success': True, 'result': value}

                executor = StreamingToolExecutor(execute, None, None)
                calls = [_call(i, 'set_node_parameter', {
                    'node_path': '/obj/pop1', 'param_name': f'p{i}', 'value': i,
                }) for i in range(5)]
                results = executor.execute_round(calls)['results_ordered']
                stop = 5 if failure is None else failure
                self.assertEqual(seen, list(range(min(stop + 1, 5))))
                self.assertEqual(len(results), 5)
                self.assertEqual([r['result'] for r in results[:stop]], list(range(stop)))
                if failure is not None:
                    self.assertEqual(results[stop]['error'], 'locked')
                    for skipped in results[stop + 1:]:
                        self.assertEqual(skipped['execution_stage'], 'not_started')
                        self.assertIn(f'call_{stop}', skipped['error'])
                    self.assertEqual(executor.execute_round([calls[(stop + 1) % 5]])
                                     ['results_ordered'][0]['success'], True)

    def test_partial_batch_keeps_slots_without_replaying_calls(self):
        first = {"success": True, "result": "first"}
        third = {"success": True, "result": "third"}
        calls = []
        def batch(requests):
            calls.append(requests)
            return [first, None, third]

        executor = StreamingToolExecutor(lambda *args: calls.append(args), None, None, batch)
        outcome = executor.execute_round([_call(index, "inspect_node", {"index": index}) for index in range(4)])
        missing = {"success": False, "error": "Tool result missing"}
        self.assertEqual(outcome["results_ordered"], [first, missing, third, missing])
        self.assertEqual(outcome["failed_count"], 2)
        self.assertEqual(len(calls), 1)

    def test_viewport_recapture_always_executes_with_registry_profile(self):
        registry = ToolRegistry()
        names = ("visual_review", "capture_viewport", "inspect_node", "set_node_parameter")
        registry.register_core_tools([
            {"type": "function", "function": {"name": name, "parameters": {}}}
            for name in names
        ])
        for name in ("visual_review", "capture_viewport"):
            with self.subTest(tool=name):
                calls = []

                def execute(tool_name, args):
                    calls.append(tool_name)
                    return {"success": True, "result": "live-%s" % len(calls)}

                executor = StreamingToolExecutor(
                    execute, lambda args: {}, lambda args: {},
                    runtime_profile_provider=registry.build_streaming_executor_profile,
                )
                args = {"target_path": "/obj/geo1/OUT"} if name == "visual_review" else {}
                first = executor.execute_round([_call(1, name, args)])
                second = executor.execute_round([_call(2, name, args)])
                executor.execute_round([_call(3, "set_node_parameter", {
                    "node_path": "/obj/geo1/box1", "parm_name": "sizex", "value": 2,
                })])
                third = executor.execute_round([_call(4, name, args)])

                self.assertEqual(calls.count(name), 3)
                self.assertEqual([result["dedup_flags"][0] for result in (first, second, third)],
                                 [False, False, False])
                self.assertEqual(len({result["results_ordered"][0]["result"]
                                      for result in (first, second, third)}), 3)
                executor.execute_round([_call(5, "inspect_node")])
                cached = executor.execute_round([_call(6, "inspect_node")])
                self.assertTrue(cached["dedup_flags"][0])
                self.assertEqual(calls.count("inspect_node"), 1)

    def _executor(self, calls, profile):
        def execute(name, args):
            calls.append(name)
            return {
                "success": True,
                "result": name,
                "metadata": {"source": "live", "tool": name},
            }

        def execute_batch(batch):
            calls.append("batch:" + ",".join(name for name, _args in batch))
            return [execute(name, args) for name, args in batch]

        return StreamingToolExecutor(
            execute,
            lambda args: execute("web_search", args),
            lambda args: execute("fetch_webpage", args),
            batch_tool_executor=execute_batch,
            runtime_profile_provider=lambda: profile,
        )

    def test_mutation_then_read_keeps_houdini_call_order(self):
        calls = []
        executor = self._executor(calls, {
            "dedup_tools": {"inspect_node"},
            "async_tools": set(),
            "batch_readonly_tools": {"inspect_node"},
            "network_mutating_tools": {"set_node_parameter"},
            "cache_invalidate_tools": {"inspect_node"},
            "execution_barrier_tools": {"set_node_parameter"},
        })

        executor.execute_round([
            _call(1, "set_node_parameter", {"node_path": "/obj/geo1/box1"}),
            _call(2, "inspect_node", {"node_path": "/obj/geo1/box1"}),
        ])

        self.assertEqual(calls, ["set_node_parameter", "inspect_node"])

    def test_successful_mode_barrier_invalidates_old_read_cache(self):
        calls = []
        executor = self._executor(calls, {
            "dedup_tools": {"inspect_node"},
            "async_tools": set(),
            "batch_readonly_tools": {"inspect_node"},
            "network_mutating_tools": set(),
            "cache_invalidate_tools": {"inspect_node"},
            "execution_barrier_tools": {"set_update_mode"},
        })
        args = {"node_path": "/obj/geo1/box1"}

        executor.execute_round([_call(1, "inspect_node", args)])
        result = executor.execute_round([
            _call(2, "set_update_mode", {"mode": "auto"}),
            _call(3, "inspect_node", args),
        ])

        self.assertEqual(calls, ["inspect_node", "set_update_mode", "inspect_node"])
        self.assertFalse(result["dedup_flags"][1])

    def test_python_failure_only_invalidates_reads_when_execution_started(self):
        registry = ToolRegistry()
        registry.register_core_tools([
            {"type": "function", "function": {"name": name, "parameters": {}}}
            for name in ("inspect_node", "execute_python")
        ])
        for stage in ("execution", "result", "not_started"):
            for cached_before in (True, False):
                with self.subTest(stage=stage, cached_before=cached_before):
                    scene = {"value": "before"}

                    def execute(name, args):
                        if name == "execute_python":
                            if stage != "not_started":
                                scene["value"] = "after"
                            return {"success": False, "execution_stage": stage}
                        return {"success": True, "result": scene["value"]}

                    executor = StreamingToolExecutor(
                        execute, None, None,
                        runtime_profile_provider=registry.build_streaming_executor_profile,
                    )
                    args = {"node_path": "/obj/geo1"}
                    initial_read = _call(1, "inspect_node", args)
                    write = _call(2, "execute_python", {"code": "update the scene"})
                    recheck = _call(3, "inspect_node", args)
                    if cached_before:
                        executor.execute_round([initial_read])
                        outcome = executor.execute_round([write, recheck])
                        index = 1
                    else:
                        executor.execute_round([initial_read, write])
                        outcome = executor.execute_round([recheck])
                        index = 0

                    self.assertEqual(outcome["results_ordered"][index]["result"], scene["value"])
                    self.assertEqual(outcome["dedup_flags"][index], stage == "not_started")

    def test_cache_hit_is_copied_and_preserves_metadata(self):
        calls = []
        executor = self._executor(calls, {
            "dedup_tools": {"inspect_node"},
            "async_tools": set(),
            "batch_readonly_tools": {"inspect_node"},
            "network_mutating_tools": set(),
            "cache_invalidate_tools": {"inspect_node"},
            "execution_barrier_tools": set(),
        })
        args = {"node_path": "/obj/geo1/box1"}

        first = executor.execute_round([_call(1, "inspect_node", args)])
        second = executor.execute_round([_call(2, "inspect_node", args)])
        second["results_ordered"][0]["metadata"]["source"] = "changed"

        self.assertTrue(second["dedup_flags"][0])
        self.assertEqual(first["results_ordered"][0]["metadata"]["source"], "live")
        self.assertEqual(second["results_ordered"][0]["metadata"]["tool"], "inspect_node")


if __name__ == "__main__":
    unittest.main()