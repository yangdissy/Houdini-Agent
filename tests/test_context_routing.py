"""Offline regression corpus. Run python -m tests.test_context_routing for timings."""
import copy
import json
import statistics
import time
import timeit

from tests.test_agent_tool_selection import AITab, _tool_names
from houdini_agent.core.agent_request_assembly import (
    ToolExposureState, build_context, finalize_context_request, normalize_history,
)
from houdini_agent.core.visual_acceptance import capture_permission_for_request
from houdini_agent.utils.ai_client import AIClient
from houdini_agent.utils.provider_adapters import AnthropicRequestAdapter
from houdini_agent.utils.token_optimizer import DynamicContextSection, TokenOptimizer
from houdini_agent.utils.tool_registry import get_tool_registry


# Prior user and assistant turns, current message, required and unrelated tools.
CASES = [
    (["整理分组", "我用 execute_python 分组"], "好，开始执行", "execute_python create_network_box", ""),
    (["请新建两个节点并连接", "好的", "继续", "好的"], "按刚才的方案做", "create_nodes_batch connect_nodes", ""),
    (["设置自定义参数", "可以", "就这样", "好的"], "继续吧", "upsert_spare_parameter get_parameter_schema", ""),
    (["整理布局", "可以"], "这次只查 USD 图层", "get_usd_layer_stack", "layout_nodes"),
    (["用 python 生成新节点", "执行脚本完成"], "看看当前选中项", "inspect_node", "execute_python create_node"),
    (["记住这个偏好", "已保存"], "你还记得我的偏好吗", "search_memory", "remember_memory save_hip"),
    (["创建节点", "我先保存再删除旧节点"], "继续", "create_node", "save_hip delete_node"),
    (["调整参数", "好的"], "新任务，整理节点布局", "layout_nodes", "set_node_parameter"),
    (["检查网络", "好的"], "又报错了，帮我排查一下", "check_errors", ""),
    (["整理节点分组", "完成"], "上次超时了，查一下进度", "get_operation_status", "create_network_box"),
    (["调整相机", "好的"], "为什么刚才没生效", "inspect_node", "set_viewport_camera"),
    (["检查文档", "完成"], "把两个节点接起来", "connect_nodes", "web_search"),
]


def selection(history, text):
    tab = object.__new__(AITab)
    tab._conversation_history = [
        dict(role="assistant" if i % 2 else "user", content=item)
        for i, item in enumerate(history + [text])
    ]
    selected = tab._select_agent_tools_for_message(text)
    registry = get_tool_registry()
    return ToolExposureState(
        registry, selected, hom_route=registry.hom_route(text),
        capture_permission=capture_permission_for_request(False, text),
    ).snapshot()


def routing():
    errors = []
    tokens = 0
    for history, text, required, unrelated in CASES:
        tools = selection(history, text)
        names = _tool_names(tools)
        mismatch = (set(required.split()) - names) | (set(unrelated.split()) & names)
        if mismatch:
            errors.append((text, sorted(mismatch)))
        tokens += TokenOptimizer().calculate_message_tokens([], tools)
    return errors, tokens


def test_turn_specific_tools():
    assert routing()[0] == []


def test_continuation_uses_run_history_and_current_permissions_only():
    tab = object.__new__(AITab)
    tab._agent_session_id = 'running'
    tab._conversation_history = [dict(role='user', content='请保存'), dict(role='user', content='好')]
    tab._agent_history = [
        dict(role="user", content=[
            dict(type="text", text="整理分组 <retrieved_context>删除</retrieved_context>"),
            dict(type="image_url", image_url=dict(url="save_hip")),
        ]),
        dict(role="assistant", content="我会调用 layout_nodes"),
        dict(role="user", content="[Selected nodes]\n保存 Python"),
        dict(role="user", content="好"),
        dict(role="user", content="[Auto-read: Network structure]\n记住"),
    ]
    tools = _tool_names(tab._select_agent_tools_for_message("好", use_web=False))
    assert "layout_nodes" in tools
    assert not tools.intersection({"execute_python", "save_hip", "delete_node", "remember_memory"})
    readonly = tab._select_agent_tools_for_message("好", mode="ask")
    assert "layout_nodes" not in _tool_names(readonly)
    assert "remember_memory" not in _tool_names(selection(["记住颜色设置", "好"], "继续"))
    assert "remember_memory" not in _tool_names(selection([], "请不要记住这句话"))
    assert "connect_nodes" in _tool_names(selection(["把它们接起来", "好的"], "就按你说的来"))


def test_multimodal_current_turn_drops_ephemeral_context_before_reuse():
    image = dict(type="image_url", image_url=dict(url="image"))
    history = [dict(role="user", content=[
        dict(type="text", text="看看 <retrieved_context>旧记忆</retrieved_context>"),
        image, dict(type="text", text="<retrieved_context>旧检索</retrieved_context>"),
    ])]
    expected = [dict(role="user", content=[dict(type="text", text="看看"), image])]
    assert normalize_history(history, True, lambda m: m, None, "") == expected
    assert AIClient._extract_compacted_history(history) == expected
    assert len(history[0]["content"]) == 3
    assert "旧记忆" in history[0]["content"][0]["text"]


def test_adapter_preserves_merged_turn_order_and_original_blocks():
    messages = [
        dict(role="user", content=[dict(type="text", text="start")]),
        dict(role="user", content="next"),
        dict(role="assistant", content="checking"),
        dict(role="assistant", content=None, tool_calls=[
            dict(id="c", function=dict(name="inspect_node", arguments="{}"))]),
        dict(role="tool", tool_call_id="c", content="result"),
        dict(role="user", content="end"),
    ]
    original = copy.deepcopy(messages)
    _, turns = AnthropicRequestAdapter().convert_messages(messages)
    assert [m["role"] for m in turns] == ["user", "assistant", "user"]
    assert [p["text"] for p in turns[0]["content"]] == ["start", "next"]
    assert turns[1]["content"][1]["id"] == turns[2]["content"][0]["tool_use_id"] == "c"
    assert turns[2]["content"][1]["text"] == "end"
    assert original == messages


def recovery():
    failed = []
    for fields, action in [
        (dict(thread_still_running=True), "get_operation_status"),
        (dict(scene_consistency="unknown"), "get_operation_status"),
        (dict(partial=True), "entire batch"),
        (dict(error_code="parameter_locked"), "get_parameter_schema"),
        (dict(error_code="tool_not_exposed"), "search_tool_contracts"),
        (dict(replay_safe=False), "replay"),
        (dict(restore_attempted=True, restore_succeeded=False), "Stop writes"),
    ]:
        result = dict(success=False, error="失败 " * 150, **fields)
        message = object.__new__(AIClient)._compress_tool_result("set_node_parameter", result)
        for native in (True, False):
            hint = AIClient._thinking_followup_hint(True, True, [("id", "set_node_parameter", {}, {})],
                                                    [result], 1, native_thinking=native)
            compact = AIClient._summarize_tool_content(message + hint)
            if action not in compact or "重新调用该工具" in hint:
                failed.append((fields, native))
    return failed


def test_recovery_after_compaction():
    assert recovery() == []


def test_compacted_recovery_keeps_only_receipt_reference_and_replay_flags():
    ref = "a" * 32
    client = object.__new__(AIClient)
    message = client._compress_tool_result("create_nodes_batch", dict(
        success=False, error="timeout " * 90, thread_still_running=True,
        operation_receipt=dict(request_ref=ref, hip_path="private_path", session_id="private_session"),
    ))
    compact = client._summarize_tool_content(message)
    assert ref in compact and "get_operation_status" in compact and "private" not in compact
    archive = dict(success=False, stored=True, partial=True, result_ref="res_" + ref,
                   replay_safe=False, audit_status="degraded", result="omitted " * 90)
    summary = json.loads(client._summarize_tool_content(json.dumps(archive) + "\n\n[提示]"))
    assert summary == {k: v for k, v in archive.items() if k != "result"}


def test_additive_budget_matches_full_recounts():
    history = []
    for i in range(9):
        history.extend([
            dict(role="user", content=[dict(type="text", text=str(i)),
                                       dict(type="image_url", image_url=dict(url="image"))]),
            dict(role="assistant", content="<think>internal</think> done", reasoning_content="thought",
                 tool_calls=[dict(id=str(i), function=dict(name="inspect_node", arguments="{}"))]),
            dict(role="tool", tool_call_id=str(i), content="geometry " * 50),
        ])
    tools = [dict(function=dict(name="inspect_node", description="inspect", parameters={"type": "object"}))]
    count = TokenOptimizer().calculate_message_tokens
    for vision in (False, True):
        for limit in (1, 500, 999, 1200, 1430, 1610, 1850, 4096):
            def assemble(counter):
                context = build_context([dict(role="system", content="rules")], copy.deepcopy(history), [
                    DynamicContextSection("rag", [dict(role="system", content="context" * 12)]),
                    DynamicContextSection("plan", [dict(role="system", content="plan")], 2),
                ])
                context.summary_message = dict(role="system", content="prior notes")
                return finalize_context_request(context, tools, [], vision, True, limit, counter,
                                                AIClient._summarize_tool_content)

            request = assemble(count)
            assert request == assemble(lambda messages, schemas: count(messages, schemas))
            assert request.budget_result.final_tokens == count(request.messages, request.tools)


def test_compression_notice_fits_without_splitting_the_last_turn():
    count = TokenOptimizer().calculate_message_tokens
    history = [dict(role="user", content=f"{i} " + "场景" * 50) for i in range(4)]

    def assemble(items, limit):
        return finalize_context_request(build_context([], items, []), [], [], True, False,
                                        limit, count, None)

    limit = assemble(history[1:], 9999).budget_result.final_tokens
    request = assemble(history, limit)
    assert request.budget_result.within_budget
    assert request.budget_result.removed_rounds == 2
    assert request.messages[-2:] == history[-2:]


def test_offline_estimate_keeps_cjk_and_ascii_weights(monkeypatch):
    monkeypatch.setenv("HOUDINI_AGENT_USE_TIKTOKEN", "0")
    symbols = "{}[]:,;()=<>+-*/|&^~!@#$%"
    cjk = "\u4e00\u9fff\u3000\u303f\uff00\uffef中文，"
    other = "alpha 3.5 🧪\u3040"
    estimate = TokenOptimizer().estimate_tokens
    for text in (symbols + cjk + other, other + cjk + symbols):
        assert estimate(text) == int(len(cjk) / 1.5 + len(symbols) + len(other) / 3.8)


def long_request(*, complete=False):
    history = []
    for i in range(384):
        history.extend([
            dict(role="user", content=f"检查节点 {i}"),
            dict(role="assistant", content="<think>检查</think>" + "节点正常，继续观察下一帧。" * 32),
        ])
    context = build_context([], history, [
        DynamicContextSection("memory", [dict(role="system", content="保留原始缓存")]),
    ])
    request = finalize_context_request(context, selection([], "你好"), [], True, False, 12000,
                                       TokenOptimizer().calculate_message_tokens, None)
    return request if complete else request.budget_result


if __name__ == "__main__":
    from houdini_agent.core.prompt_manager import build_system_prompt_sections
    from houdini_agent.utils.token_optimizer import count_tokens
    from houdini_agent.utils.ultra_optimizer import UltraOptimizer

    for fn in (routing, recovery, long_request):
        result = fn()
        timings = []
        for _ in range(5):
            start = time.perf_counter()
            fn()
            timings.append((time.perf_counter() - start) * 1000)
        print(fn.__name__, result, "median ms", round(statistics.median(timings), 3))
    for full in (True, False):
        sections = build_system_prompt_sections(False, full, "zh")
        prompt = UltraOptimizer.compress_system_prompt("".join(s.content for s in sections))
        print("full" if full else "core", count_tokens(prompt))
    turns = [dict(role="user", content=str(i)) for i in range(4000)]
    samples = timeit.repeat(lambda: AnthropicRequestAdapter().convert_messages(turns), number=1, repeat=9)
    print("adjacent user turns median ms", round(statistics.median(samples) * 1000, 3))
