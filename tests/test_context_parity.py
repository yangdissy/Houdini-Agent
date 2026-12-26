"""Synthetic request snapshots for cross-revision comparisons, never host history."""
import copy
import json
import os
from dataclasses import asdict
from pathlib import Path
from unittest.mock import Mock, patch

from tests.test_context_routing import (
    AIClient, DynamicContextSection, TokenOptimizer, build_context, finalize_context_request,
    long_request, normalize_history, selection, _tool_names,
)
from houdini_agent.core.context_manager_mixin import ContextManagerMixin
from houdini_agent.utils.token_optimizer import CompressionStrategy, LLMSummarizer, _get_encoding


# Fixed before the second refactor. Report misses as well as successes.
VARIANTS = [
    (["把节点按功能分组", "我会使用 layout_nodes"], "可以，请继续吧", "layout_nodes", "delete_node"),
    (["按顺序连接节点", "收到", "好的", "准备好了"], "下一步", "connect_nodes", "save_hip"),
    (["制作一个新节点", "明白"], "那就照做", "create_node", "execute_python"),
    (["创建参数界面", "可以"], "照刚才说的办", "upsert_spare_parameter", "save_hip"),
    (["整理节点位置", "准备好了"], "Go ahead!", "layout_nodes", "create_node"),
    (["用脚本创建一组节点", "好的"], "改问一下，列出 USD 图层", "get_usd_layer_stack", "execute_python"),
    (["删除临时节点", "已删除"], "检查现有输出", "inspect_node", "delete_node"),
    (["保存工程", "已保存"], "这次看看性能", "perf_start_profile", "save_hip"),
    (["请记住单位是米", "成功"], "回忆一下单位", "search_memory", "remember_memory"),
    (["检查网络", "我用 execute_python"], "不用了，查看图层", "get_usd_layer_stack", "execute_python"),
    (["整理节点图", "可以"], "仅诊断这次错误", "check_errors", "layout_nodes"),
    (["查看文档", "好"], "给两个节点连根线", "connect_nodes", "web_search"),
    (["调整镜头", "改好了"], "好像没反应", "inspect_node", "set_viewport_camera"),
    (["检查网络", "好的"], "不要记住这次讨论", "search_tool_contracts", "remember_memory"),
    (["改名", "改好了"], "能不能看一下报错", "check_errors", "rename_node"),
    (["搭建新网络", "好的"], "接着来", "create_nodes_batch", "execute_shell"),
]


def variants():
    missed = []
    for previous, current, required, excluded in VARIANTS:
        names = _tool_names(selection(previous, current))
        if required not in names or excluded in names:
            missed.append(current)
    return missed


def test_no_unrelated_tools_on_topic_switch():
    for history, current, _, excluded in VARIANTS:
        assert excluded not in _tool_names(selection(history, current)), current


def requests_for_comparison():
    history = []
    for i in range(6):
        history.extend([
            dict(role="user", content=[
                dict(type="text", text=f"第{i}轮 检查 node{i}"),
                dict(type="image_url", image_url=dict(url=f"img{i}")),
            ]),
            dict(role="assistant", content=f"<think>hidden{i}</think>答复 {i}", thinking="private",
                 reasoning_content=f"reason{i}", tool_calls=[
                     dict(id=f"{i}-{j}", function=dict(name="inspect_node", arguments=json.dumps({"n": j})))
                     for j in range(2)
                 ]),
            *[dict(role="tool", tool_call_id=f"{i}-{j}", content=f"{i}-{j} " + "结果 " * 80) for j in (1, 0)],
        ])
    tools = [dict(function=dict(name="inspect_node", description="查看节点", parameters={"type": "object"}))]
    count = TokenOptimizer().calculate_message_tokens
    for vision in (False, True):
        for reasoning in (False, True):
            def render(turns, budget, counter=count):
                body = normalize_history(copy.deepcopy(turns), vision, lambda m: m, None, "image")
                context = build_context([dict(role="system", content="required")], body, [
                    DynamicContextSection("rag", [dict(role="system", content="temporary-doc")], 0),
                    DynamicContextSection("memory", [dict(role="system", content="temporary-memory")], 1),
                ])
                return finalize_context_request(context, tools, [], vision, reasoning, budget, counter,
                                                AIClient._summarize_tool_content)

            for keep in (2, 3, 5, 6):
                edge = render(history[-keep * 4:], 100000).budget_result.final_tokens
                for offset in (-1, 0, 1):
                    limit = edge + offset
                    request = render(history, limit)
                    assert request == render(history, limit, lambda m, t: count(m, t))
                    assert request.budget_result.final_tokens == count(request.messages, tools)
                    yield f"{vision}-{reasoning}-{keep}-{offset}", request


def test_actual_messages_roles_and_pairs():
    for case, request in requests_for_comparison():
        messages = request.messages
        users = [m for m in messages if m["role"] == "user"]
        assert len(users) >= 2 and request.tools[0]["function"]["name"] == "inspect_node"
        if case.endswith(("-3-0", "-3-1", "-2--1", "-2-0", "-2-1")):
            assert request.budget_result.within_budget
            retained = int(case.split("-")[2])
            assert len(users) == retained and request.budget_result.removed_rounds == 6 - retained
            assert messages[2] == dict(role="system", content=f"已省略{6 - retained}轮")
            assert [message["tool_call_id"] for message in messages if message["role"] == "tool"] == [
                f"{i}-{j}" for i in range(6 - retained, 6) for j in (1, 0)]
        if not request.budget_result.within_budget:
            assert len(users) == 2 and not request.retained_dynamic_sections
        assert messages[0] == dict(role="system", content="required")
        assert ("img5" in repr(messages)) == case.startswith("True")
        assert "hidden" not in repr(messages) and "private" not in repr(messages)
        for i, msg in enumerate(messages):
            if msg is not users[-1]:
                assert "temporary-" not in repr(msg)
            if msg["role"] == "assistant":
                assert ("reasoning_content" in msg) == (case.split("-")[1] == "True")
                ids = [c["id"] for c in msg["tool_calls"]]
                assert [m["tool_call_id"] for m in messages[i+1:i+3]] == ids[::-1]
            elif msg["role"] == "tool":
                assert msg["content"].startswith(msg["tool_call_id"])


def test_merge_adjacent_prose_without_merging_tool_calls_or_system_roles():
    image = dict(type="image_url", image_url=dict(url="img"))
    messages = [
        dict(role="system", content="scope"),
        dict(role="system", content="rules"),
        dict(role="user", content="first"),
        dict(role="user", content=[dict(type="text", text="last"), image]),
        dict(role="assistant", content="checking"),
        dict(role="assistant", content=None, tool_calls=[
            dict(id=key, function=dict(name="read", arguments="{}")) for key in ("a", "b")
        ]),
        dict(role="tool", tool_call_id="orphan", content="unknown"),
        dict(role="tool", tool_call_id="b", content="ok"),
        dict(role="assistant", content="answer"),
    ]
    original = copy.deepcopy(messages)
    fixed = ContextManagerMixin._fix_message_alternation(messages)
    assert original == messages
    assert fixed[2]["content"] == [dict(type="text", text="first\n\nlast"), image]
    clean = object.__new__(AIClient)._sanitize_working_messages(fixed)
    assert [m["role"] for m in clean] == [
        "system", "system", "user", "assistant", "assistant", "tool", "tool", "assistant",
    ]
    assert [m["tool_call_id"] for m in clean[5:7]] == ["a", "b"]
    assert clean[6]["content"] == "ok"


def test_inline_and_separate_history_apis():
    optimizer = TokenOptimizer()
    history = []
    for n in range(16):
        history.extend([dict(role="user", content=str(n)), dict(role="assistant", content="A\nB\nC\nD")])
    for strategy in CompressionStrategy:
        legacy, stats = optimizer.compress_context_rounds(history, 2, strategy)
        separate = optimizer.compress_context(history, 2, strategy)
        assert legacy == [dict(role="system", content=separate.summary)] + history[-4:]
        assert separate.messages == history[-4:]
        assert stats == {k: separate.stats[k] for k in stats}
        assert stats["compressed_tokens"] == optimizer.calculate_message_tokens(legacy)
        assert stats["compressed"] == 28 and stats["kept"] == 4
    # Legacy API keeps exact trailing whitespace. Independent summaries are stripped.
    legacy, _ = optimizer.compress_context_rounds(
        [dict(role="user", content="test  ")], 0, CompressionStrategy.AGGRESSIVE)
    assert legacy[0]["content"].endswith("test  ")


def test_summary_and_fallback_keep_same_handover_role_boundaries():
    client = object.__new__(AIClient)
    messages = [dict(role="system", content="required")]
    for i in range(6):
        messages.append(dict(role="user", content=str(i) * 150))
        messages.append(dict(role="assistant", content="reply"))
    for summary in ("confirmed checkpoint", ""):
        meta = {}
        with patch.object(LLMSummarizer, "summarize_rounds", return_value=summary):
            result = client._smart_compress_in_loop(
                messages, [], 200, model="test", provider="offline", state_context="todo", meta_out=meta,
            )
        assert result[0] == messages[0]
        assert result[1]["role"] == "user" and "todo" in result[1]["content"]
        assert result[2]["role"] == "assistant"
        assert meta["used_llm"] == bool(summary)
        assert meta["after_tokens"] == TokenOptimizer().calculate_message_tokens(result)
        assert result[-4:] == messages[-4:]


def test_nonstream_retry_preserves_request_controls():
    client = object.__new__(AIClient)
    client._max_retries = 2
    client._retry_delay = 0
    client._get_api_key = lambda provider: "synthetic"
    client._http_session = Mock()
    rejected = Mock(status_code=400, text="temperature must be 1")
    rejected.json.return_value = {"error": {"message": rejected.text}}
    accepted = Mock(status_code=200)
    accepted.json.return_value = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}
    client._http_session.post.side_effect = [rejected, accepted]
    result = client.chat([dict(role="user", content="question", response_items=[], thinking_blocks=[])],
                         model="synthetic", provider="openrouter", response_format={"type": "json_object"})
    assert result["content"] == "ok"
    request = client._http_session.post.call_args.kwargs
    assert request["json"]["messages"] == [dict(role="user", content="question")]
    assert request["json"]["temperature"] == 1
    assert request["json"]["response_format"] == {"type": "json_object"}
    assert "stream_options" not in request["json"]
    assert request["headers"]["X-OpenRouter-Title"] == "Houdini Agent"


# Independent follow-ups and negative controls, all history is synthetic.
FOLLOW_UPS = [
    "行，那就照刚才的方案往下做吧",
    "那麻烦你接着上次的计划继续做",
    "请继续完成刚才的步骤",
    "就按前面说的来吧",
    "好的，请接着往下做一下。",
    "按你刚才说的继续执行",
]
WIRING = ["给这俩节点拉一条线", "在两个 SOP 之间牵根线", "节点之间接一根线"]
BLOCKED = [
    (["创建参数界面", "可以"], "别照刚才的办了"),
    (["创建参数界面", "可以"], "继续查看 USD 图层"),
    (["创建参数界面", "可以"], "就按刚才说的来，不过改成查文档"),
    (["创建参数界面", "可以"], "继续吗？"),
    (["创建参数界面", "可以"], "先不要继续"),
    (["创建参数界面", "可以"], "换个场景继续"),
    (["不要创建参数界面", "好"], "继续"),
    (["创建参数界面还是整理布局", "选哪个？"], "继续"),
    (["创建参数界面", "已完成"], "继续"),
    (["创建参数界面", "取消了"], "继续"),
    (["创建参数界面", ""], "继续"),
    ([], "照刚才说的做"),
    ([], "别给这两个节点拉一根线"),
    ([], "画一条曲线"),
    ([], "连根线"),
    (["删除节点", "好"], "继续"),
    (["保存工程", "可以"], "继续"),
    (["检查节点", "我会调用 delete_node"], "继续"),
]


def test_modified_continuations_and_negative_controls():
    assert not variants()
    for message in FOLLOW_UPS:
        assert "upsert_spare_parameter" in _tool_names(selection(["创建参数界面", "可以"], message))
    for history, message in BLOCKED:
        names = _tool_names(selection(history, message))
        # A new topic may trigger its own tools. It must not inherit earlier ones.
        assert names == _tool_names(selection([], message)), (history, message)
        assert not names.intersection({"connect_nodes", "delete_node", "save_hip"})


def test_scene_bound_reference_expires_on_reload_session_or_history_change():
    from houdini_agent.core.main_window import MainWindow
    from houdini_agent.core.send_orchestrator_mixin import _previous_task, _routing_anchor
    tab = Mock(_agent_session_id="A", _routing_anchor=None)
    tab._operation_identity.return_value = dict(scene_id="a", hip_path="synthetic")
    history = [dict(role="user", content="整理布局"), dict(role="assistant", content="可以"),
               dict(role="user", content="继续")]
    for change in ("reload", "clear", "session", "scene", "unknown", "history"):
        tab._agent_session_id = "A"
        tab._operation_identity.return_value["scene_id"] = "a"
        _routing_anchor(tab, "整理布局")
        anchor = _routing_anchor(tab, "继续")
        assert anchor is not None and "整理布局" in _previous_task(history, anchor)
        if change in ("reload", "clear"):
            with patch("houdini_agent.core.main_window.hou") as hou:
                events = hou.hipFileEventType
                MainWindow._on_hip_event(Mock(ai_tab=tab), events.BeforeLoad if change == "reload" else events.BeforeClear)
        elif change == "session":
            tab._agent_session_id = "B"
        elif change == "history":
            assert not _previous_task([dict(role="user", content="调整镜头")] + history[1:], anchor)
            continue
        else:
            tab._operation_identity.return_value["scene_id"] = change
        assert _routing_anchor(tab, "照刚才说的做") is None
        assert _routing_anchor(tab, "继续") is None


# Synthetic replacement targets, unrelated requests and ambiguous references.
TARGETS = [
    ("检查 /obj/a/old 的参数", "更正，节点是 /obj/a/new", "get_parameter_schema"),
    ("给 /obj/source1 设置参数", "不是 /obj/source1，是 /obj/source2", "set_node_parameter"),
    ("整理 /obj/treeA 的布局", "刚才说错了，换成 /obj/treeB", "layout_nodes"),
    ("检查 /obj/red 的错误", "目标改为 /obj/green", "check_errors"),
    ("给 /obj/n1 添加自定义参数", "对象换成 /obj/n2，其余不变", "upsert_spare_parameter"),
    ("查看 /stage/sceneA 的图层", "应该是 /stage/sceneB，其他照旧", "get_usd_layer_stack"),
    ("查看 /obj/old 的几何信息", "改看 /obj/new", "get_geometry_summary"),
    ("把 /obj/geo1/in 连接到 /obj/geo1/out1", "下游改为 /obj/geo1/out2", "connect_nodes"),
    ("检查 /obj/rock 的性能", "前面路径写错了，用 /obj/water", "perf_start_profile"),
    ("修改 /obj/g/a 的参数", "不对，是 /obj/g/b", "set_node_parameter"),
    ("调整 /obj/cam1 相机", "上一条的目标改成 /obj/cam2", "set_viewport_camera"),
    ("分析 /obj/fx/cache1 的错误", "仍按刚才的方案，节点换成 /obj/fx/cache2", "check_errors"),
]
UNRELATED = [
    ("创建节点", "帮我检查一下这份合同", "create_node"),
    ("整理布局", "不是这个，换一个", "layout_nodes"),
    ("调整参数", "不要继续，改看 /obj/next", "set_node_parameter"),
    ("整理布局", "换个场景，目标改成 /obj/temp", "layout_nodes"),
    ("调整参数", "目标换成合同里的地址", "set_node_parameter"),
    ("检查错误", "不是 /obj/a，是 /obj/b 还是 /obj/c？", "check_errors"),
    ("创建自定义参数", "不是这个任务，查一下天气", "upsert_spare_parameter"),
    ("连接 /obj/old 到 /obj/u", "别连接了，节点改为 /obj/b", "connect_nodes"),
    ("调整参数", "新任务，改成查看 USD 图层", "set_node_parameter"),
    ("整理布局", "目标是明年完成项目", "layout_nodes"),
]


def test_worker_routes_without_guessing_endpoints_or_authorizing_writes():
    from queue import Queue
    from types import SimpleNamespace
    from tests.test_context_routing import AITab
    from houdini_agent.core.send_orchestrator_mixin import SendOrchestratorMixin, _routing_anchor

    run = Mock(_agent_session_id="A", _pending_terminal_events=Queue(), _cached_prompt_core_no_think="base",
               _memory_initialized=False, _auto_optimize=False, _SILENT_TOOLS=set(), _PLAN_SILENT_TOOLS=set())
    run._harness_state = SimpleNamespace(run_id="test", session_id="A", audit_state={})
    run._get_personality_injection.return_value = run._get_user_rules_injection.return_value = ""
    run._build_manual_mode_directive.return_value = run._get_context_reminder.return_value = ""
    run._auto_rag_retrieve.return_value = run._activate_long_term_memory.return_value = ""
    run._fix_message_alternation.side_effect = lambda messages: messages
    run._select_agent_tools_for_message.side_effect = lambda *a, **kw: AITab._select_agent_tools_for_message(run, *a, **kw)
    run.client.is_stop_requested.return_value = False
    run.token_optimizer = TokenOptimizer()

    def request(text, anchor=None, previous="创建参数界面", limit=64000):
        run._agent_history = [dict(role="user", content=previous), dict(role="assistant", content="可以"),
                              dict(role="user", content=text)]
        run._run_session = SimpleNamespace(session_id="A", context_anchor={}, context_summary="",
                                           conversation_history=run._agent_history)
        with patch("houdini_agent.core.send_orchestrator_mixin.execute_agent_request", return_value={}) as send:
            SendOrchestratorMixin._run_agent(run, dict(provider="offline", model="offline", use_agent=True,
                use_web=False, use_think=False, context_limit=limit, user_message=text, routing_anchor=anchor))
        result = send.call_args.args[1]
        assert result.messages[-1]["content"] == text
        assert not any("tool_calls" in m for m in result.messages)
        return result

    def retarget(previous, text, scene="same"):
        tab = Mock(_agent_session_id="A", _routing_anchor=None)
        tab._operation_identity.return_value = dict(scene_id="same", hip_path="synthetic")
        _routing_anchor(tab, previous)
        tab._operation_identity.return_value["scene_id"] = scene
        return request(text, _routing_anchor(tab, text), previous)

    for previous, current, required in TARGETS:
        result = retarget(previous, current)
        assert required in _tool_names(result.tools), current
        assert result.messages[-3]["content"] == previous
    for previous, current, forbidden in UNRELATED:
        assert forbidden not in _tool_names(retarget(previous, current).tools), current
    previous, current, required = TARGETS[1]
    for result in (
        retarget(previous, current, scene="changed"),
        retarget(previous, "不是 /obj/other，是 /obj/replacement"),
        retarget("调整 /obj/first 和 /obj/second 的参数", "目标换成 /obj/new"),
        retarget("删除 /obj/old", "更正，节点是 /obj/new"),
        retarget("检查合同文本", "更正，目标是 /obj/new"),
    ):
        assert "澄清" in result.messages[0]["content"]
        assert not {required, "delete_node"} & _tool_names(result.tools)
    for message in WIRING:
        result = request(message)
        schema = next(t["function"] for t in result.tools if t["function"]["name"] == "connect_nodes")
        assert set(schema["parameters"]["required"]) >= {"from_path", "to_path"}
        assert "禁止猜测" in result.messages[0]["content"]
    assert "connect_nodes" not in _tool_names(request("不要给两个节点连根线").tools)
    current = "照刚才说的办"
    valid = request(current, hash("创建参数界面"))
    assert "upsert_spare_parameter" in _tool_names(valid.tools)
    assert "重新明确确认" in valid.messages[0]["content"]
    modified = request("接着，按照之前那套方案执行", hash("创建参数界面"))
    assert "upsert_spare_parameter" in _tool_names(modified.tools)
    correction = "继续，名字换成 emit_rate"
    assert "upsert_spare_parameter" in _tool_names(request(correction, hash("创建参数界面")).tools)
    assert "澄清" in request(correction).messages[0]["content"]
    explicit = request("使用 connect_nodes 连接两个节点，再整理布局并检查错误", limit=15000)
    assert {"connect_nodes", "get_node_connections", "search_tool_contracts"} <= _tool_names(explicit.tools)
    assert TokenOptimizer().calculate_message_tokens([], explicit.tools) <= 5000
    for anchor, previous in ((None, "创建参数界面"), (hash("删除节点"), "删除节点")):
        refused = request(current, anchor, previous)
        assert "澄清" in refused.messages[0]["content"]
        assert run._tool_exposure.mode == "ask"
        run._tool_exposure.load("delete_node")
        assert not run._tool_exposure.exposed_names().intersection({"delete_node", "upsert_spare_parameter"})
    run._operation_identity.assert_not_called()
    run._execute_tool_with_policy.assert_not_called()


def test_notice_replaces_old_summary_without_charging_for_discarded_text():
    count = TokenOptimizer().calculate_message_tokens
    history = [dict(role="user", content=str(i) + "新任务" * 50) for i in range(6)]

    def assemble(summary, limit, counter=count):
        context = build_context([], copy.deepcopy(history), [])
        context.summary_message = dict(role="system", content=summary)
        return finalize_context_request(context, [], [], False, False, limit, counter, None)

    limit = assemble("old", 99999).budget_result.final_tokens - 1
    expected = assemble("old", limit)
    assert expected.messages[-5:] == history[-5:]
    assert expected.budget_result.removed_rounds == 1
    assert expected.budget_result.within_budget
    for counter in (count, lambda m, t: count(m, t)):
        assert assemble("old " * 5000, limit, counter) == expected


if __name__ == "__main__":
    import statistics
    import sys
    import time
    root = Path(sys.argv[1])
    for mode in ("0", "1"):
        os.environ["HOUDINI_AGENT_USE_TIKTOKEN"] = mode
        assert (_get_encoding("") is not None) == (mode == "1"), "install cl100k_base first"
        selection([], "你好")
        samples = []
        for i in range(3):
            start = time.perf_counter()
            request = long_request(complete=True)
            samples.append((time.perf_counter() - start) * 1000)
            assert TokenOptimizer().calculate_message_tokens(request.messages, request.tools) == request.budget_result.final_tokens
            snapshot = json.dumps(asdict(request), default=sorted, sort_keys=True, ensure_ascii=False)
            if i:
                assert snapshot == first
            else:
                first = snapshot
        root.with_suffix(".long." + mode + ".json").write_text(first, encoding="utf-8")
        print(mode, "median ms", statistics.median(samples), request.budget_result)
        records = {label: asdict(request) for label, request in requests_for_comparison()}
        root.with_suffix("." + mode + ".json").write_text(
            json.dumps(records, default=sorted, sort_keys=True, ensure_ascii=False), encoding="utf-8")
        print(mode, "variant misses", variants())
