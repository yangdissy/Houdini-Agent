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
