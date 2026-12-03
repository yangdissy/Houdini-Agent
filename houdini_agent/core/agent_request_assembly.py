# -*- coding: utf-8 -*-
"""Pure-ish assembly of provider messages and tool schemas for an agent request."""

import copy
import re
import threading
import uuid
import time

from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence

from houdini_agent.utils.token_optimizer import (
    ContextAssembly,
    ContextPruneResult,
    DynamicContextSection,
    build_context_assembly,
    compress_old_round_tool_results,
    flatten_context_rounds,
    plan_context_rounds,
    prune_context_assembly_to_token_target,
)


_INTERNAL_FIELDS = frozenset({
    '_reply_content', '_tool_summary', 'thinking',
    'python_shells', 'system_shells',
})

_VISION_CAPABILITY_DIRECTIVES: Dict[bool, str] = {
    True: (
        'Current Model Vision Capability: supports_vision=true. '
        'Review attached viewport images against the requested goal and report technical facts '
        'separately. Screenshot success alone is not verification; use inconclusive when evidence is missing.'
    ),
    False: (
        'Current Model Vision Capability: supports_vision=false. '
        'Complete applicable technical checks and preserve their findings. For a viewport-visible task, '
        'report visual_observations as not reviewed and the visual verdict as inconclusive; '
        'recommend a vision-capable model. Do not automatically capture_viewport or repeatedly discover '
        'visual_review. Use capture_viewport only when the user explicitly requests a saved screenshot '
        'with output_path; that file is not model visual verification.'
    ),
}


@dataclass
class AgentRequest:
    """The authoritative provider payload produced by request assembly."""

    messages: List[dict]
    tools: List[dict]
    budget_result: ContextPruneResult


class ToolExposureState:
    """Own one run's permission-filtered, bounded provider tool schemas."""

    def __init__(self, registry, initial_tools: Sequence[dict], mode: str = "agent",
                 use_web: bool = True, supports_vision: bool = True,
                 max_schema_tokens: int = 16000, record_event=None):
        from houdini_agent.utils.token_optimizer import TokenOptimizer

        self.registry = registry
        self.mode = mode
        self.use_web = use_web
        self.supports_vision = supports_vision
        self.max_schema_tokens = max_schema_tokens
        self._record_event = record_event
        self._lock = threading.RLock()
        self._counter = TokenOptimizer().calculate_message_tokens
        initial_names = {tool.get("function", {}).get("name", "") for tool in initial_tools}
        self._names = [meta["name"] for meta in registry.list_all() if meta["name"] in registry._expand_tool_dependencies(initial_names)]
        if self._counter([], tools=self.snapshot()) > self.max_schema_tokens:
            raise ValueError("Initial tool schemas exceed the request tool budget")

    def _allowed(self, name: str) -> bool:
        if self.registry.policy.error or not self.registry.is_tool_allowed_in_mode(name, self.mode):
            return False
        if not self.use_web and name in {"web_search", "fetch_webpage"}:
            return False
        return self.supports_vision or name not in ("visual_review", "capture_network")

    def _schemas(self, names: Sequence[str]) -> List[dict]:
        from houdini_agent.utils.ultra_optimizer import UltraOptimizer

        schemas = [self.registry.get_meta(name).schema for name in names if self._allowed(name)]
        return finalize_tools(UltraOptimizer.optimize_tool_definitions(schemas), [], self.supports_vision)

    def snapshot(self) -> List[dict]:
        with self._lock:
            return self._schemas(self._names)

    def exposed_names(self) -> frozenset:
        with self._lock:
            return frozenset(self._names)

    def load(self, query: str = "", tags=None, mode: str = "", limit: int = 5) -> dict:
        if mode and mode != self.mode:
            return {"success": False, "error": "Discovery cannot change the host execution mode"}
        contracts = self.registry.search_contracts(query=query, mode=self.mode, tags=set(tags or ()), limit=min(20, max(1, limit)), enabled_only=True)
        matches = [contract for contract in contracts if self._allowed(contract["name"])]
        if not matches:
            return {"success": False, "error": "No enabled, permitted tools match this query"}
        with self._lock:
            requested = self.registry._expand_tool_dependencies({contract["name"] for contract in matches})
            added = [meta["name"] for meta in self.registry.list_all()
                     if meta["name"] in requested and meta["name"] not in self._names and self._allowed(meta["name"])]
            candidate = self._names + added
            schemas = self._schemas(candidate)
            tokens = self._counter([], tools=schemas)
            if tokens > self.max_schema_tokens:
                return {"success": False, "error": "Tool schema budget exceeded; narrow the query", "error_code": "tool_schema_budget"}
            self._names = candidate
        self._record({"event_type": "tool_exposure", "action": "load", "loaded_tools": added,
                      "schema_count": len(schemas), "schema_tokens": tokens})
        return {"success": True, "result": {
            "matches": [{"name": contract["name"], "description": contract["schema"]["function"].get("description", "")[:200]}
                        for contract in matches],
            "loaded_tools": added, "schema_count": len(schemas), "schema_tokens": tokens,
            "available": "Loaded tools are callable in the next model request, not in this response.",
        }}

    def reject(self, name: str, provider_tool_call_id: str = "") -> dict:
        call_id = uuid.uuid4().hex
        self._record({"event_type": "tool_policy", "tool": name, "action": "deny",
                      "reason_code": "tool_not_exposed", "call_id": call_id,
                      "provider_tool_call_id": provider_tool_call_id,
                      "execution_status": "not_started"})
        self._record({"event_type": "tool_call", "phase": "result", "tool": name,
                      "call_id": call_id, "provider_tool_call_id": provider_tool_call_id,
                      "success": False, "execution_status": "not_started", "error_code": "tool_not_exposed"})
        return {"success": False, "error": "Tool was not exposed in this request; search and load it for the next request.",
                "error_code": "tool_not_exposed"}

    def record_skip(self, name: str, reason: str, provider_tool_call_id: str = "") -> None:
        self._record({"event_type": "tool_call", "phase": "result", "tool": name,
                      "call_id": uuid.uuid4().hex, "provider_tool_call_id": provider_tool_call_id,
                      "success": reason == "cache_hit", "execution_status": reason})

    def record_link(self, name: str, result: dict, provider_tool_call_id: str) -> None:
        if result.get("audit_call_id"):
            self._record({"event_type": "tool_call_link", "tool": name,
                          "call_id": result["audit_call_id"], "provider_tool_call_id": provider_tool_call_id})

    def _record(self, record: dict) -> None:
        if self._record_event is not None:
            self._record_event(dict(record, schema_version=2, timestamp=round(time.time(), 3)))


def has_prior_completed_turn(history: Sequence[dict]) -> bool:
    """Return whether history contains an assistant response before the current turn."""
    return any(message.get('role') == 'assistant' for message in history)


def normalize_history(
    history: Sequence[dict],
    supports_vision: bool,
    fix_alternation: Callable[[List[dict]], List[dict]],
    tool_result_text: Callable[[str, str], str],
    image_placeholder: str,
) -> List[dict]:
    """Remove internal metadata and keep images only on the current vision turn."""
    last_user_idx = None
    for idx in range(len(history) - 1, -1, -1):
        if history[idx].get('role') == 'user':
            last_user_idx = idx
            break

    normalized = []
    for idx, msg in enumerate(history):
        role = msg.get('role', '')
        if role == 'tool':
            if msg.get('tool_call_id'):
                normalized.append({k: v for k, v in msg.items() if k not in _INTERNAL_FIELDS})
            else:
                tool_name = msg.get('name', 'unknown')
                content = msg.get('content', '')
                normalized.append({
                    'role': 'assistant',
                    'content': tool_result_text(tool_name, content[:500]),
                })
        elif role == 'assistant':
            normalized.append({k: v for k, v in msg.items() if k not in _INTERNAL_FIELDS})
        elif role == 'user':
            content = msg.get('content')
            if isinstance(content, list) and not (idx == last_user_idx and supports_vision):
                text_parts = [
                    strip_ephemeral_context(part.get('text', '')) for part in content
                    if isinstance(part, dict) and part.get('type') == 'text'
                ]
                normalized.append({
                    'role': 'user',
                    'content': '\n'.join(text for text in text_parts if text) or image_placeholder,
                })
            elif isinstance(content, str) and '<retrieved_context>' in content:
                cleaned_msg = msg.copy()
                cleaned_msg['content'] = strip_ephemeral_context(content)
                normalized.append(cleaned_msg)
            else:
                normalized.append(msg)
        elif role == 'system':
            normalized.append(msg)
    return fix_alternation(normalized)


def prepare_history_for_request(
    history: Sequence[dict],
    supports_vision: bool,
    fix_alternation: Callable[[List[dict]], List[dict]],
    tool_result_text: Callable[[str, str], str],
    image_placeholder: str,
    summarize_tool_content: Optional[Callable[[str, int], str]],
    protect_recent_rounds: int = 3,
    compact_old_tools: bool = True,
) -> List[dict]:
    """Normalize a request copy; optionally compact stale tool output outside recent rounds."""
    normalized = normalize_history(
        history,
        supports_vision=supports_vision,
        fix_alternation=fix_alternation,
        tool_result_text=tool_result_text,
        image_placeholder=image_placeholder,
    )
    if not compact_old_tools:
        return normalized
    rounds = plan_context_rounds(normalized, protect_recent_rounds=0).rounds
    compress_old_round_tool_results(
        rounds,
        protect_recent_rounds=protect_recent_rounds,
        summarize_fn=summarize_tool_content,
    )
    return flatten_context_rounds(rounds)


_EPHEMERAL_CONTEXT_RE = re.compile(
    r"\n*<retrieved_context>[\s\S]*?</retrieved_context>\s*",
    re.MULTILINE,
)


def strip_ephemeral_context(text: str) -> str:
    """Strip ephemeral <retrieved_context> blocks before persistence or re-use."""
    if not isinstance(text, str) or "<retrieved_context>" not in text:
        return text
    return _EPHEMERAL_CONTEXT_RE.sub("", text).strip()


def append_ephemeral_context_to_last_user(
    messages: List[dict],
    dynamic_texts: Sequence[str],
) -> List[dict]:
    """Append per-turn RAG/memory/plan context to the last user message without mutating history."""
    chunks = [str(item).strip() for item in dynamic_texts if isinstance(item, str) and item.strip()]
    if not chunks:
        return list(messages)

    tagged = "<retrieved_context>\n" + "\n\n".join(chunks) + "\n</retrieved_context>"
    result = list(messages)
    last_user_idx = None
    for idx in range(len(result) - 1, -1, -1):
        if result[idx].get("role") == "user":
            last_user_idx = idx
            break

    if last_user_idx is None:
        result.append({"role": "user", "content": tagged})
        return result

    user_msg = copy.deepcopy(result[last_user_idx])
    content = user_msg.get("content")
    if isinstance(content, list):
        content.append({"type": "text", "text": "\n\n" + tagged})
    else:
        base = str(content or "")
        sep = "\n\n" if base.strip() else ""
        user_msg["content"] = f"{base}{sep}{tagged}"
    result[last_user_idx] = user_msg
    return result


def normalize_provider_messages(messages: Sequence[dict], is_reasoning_model: bool) -> List[dict]:
    """Reduce messages to provider fields and normalize assistant reasoning/content."""
    normalized = []
    for msg in messages:
        role = msg.get('role', 'user')
        content = msg.get('content')
        has_tool_calls = 'tool_calls' in msg
        clean_msg = {'role': role}
        if role == 'assistant' and has_tool_calls:
            clean_msg['content'] = content
        else:
            clean_msg['content'] = content if content is not None else ''
        if is_reasoning_model and role == 'assistant':
            clean_msg['reasoning_content'] = msg.get('reasoning_content', '')
        for field in ('tool_calls', 'tool_call_id', 'name', 'thinking_blocks'):
            if field in msg:
                clean_msg[field] = msg[field]
        if role == 'assistant' and clean_msg.get('content'):
            cleaned_content = re.sub(
                r'<think>[\s\S]*?</think>', '', clean_msg['content']
            ).strip()
            clean_msg['content'] = cleaned_content or None
        normalized.append(clean_msg)
    return normalized


def finalize_tools(
    selected_tools: Sequence[dict],
    registry_tools: Sequence[dict],
    supports_vision: bool,
) -> List[dict]:
    """Merge registry schemas and degrade viewport capture for non-vision models."""
    tools = list(selected_tools)
    existing_names = {tool.get('function', {}).get('name', '') for tool in tools}
    for schema in registry_tools:
        name = schema.get('function', {}).get('name', '')
        if name not in existing_names:
            tools.append(schema)
            existing_names.add(name)
    if supports_vision:
        return tools

    degraded = []
    for tool in tools:
        tool_name = tool.get('function', {}).get('name')
        if tool_name in ('visual_review', 'capture_network'):
            continue
        if tool_name == 'capture_viewport':
            tool = copy.deepcopy(tool)
            tool['function']['description'] = (
                "截取当前 Houdini 3D 视口快照并保存到文件。"
                "当前模型不支持图片分析，截图将保存到 output_path 指定的路径供用户查看。"
                "必须指定 output_path 参数。"
            )
        degraded.append(tool)
    return degraded


def build_context(
    prefix_messages: Sequence[dict],
    history_messages: Sequence[dict],
    dynamic_sections: Sequence[DynamicContextSection],
) -> ContextAssembly:
    """Create mutable budgeting state before optional sleep side effects occur."""
    return build_context_assembly(
        prefix_messages=list(prefix_messages),
        history_messages=list(history_messages),
        dynamic_sections=list(dynamic_sections),
    )


def finalize_context_request(
    assembly: ContextAssembly,
    selected_tools: Sequence[dict],
    registry_tools: Sequence[dict],
    supports_vision: bool,
    is_reasoning_model: bool,
    context_limit: int,
    count_tokens: Callable[[List[dict], Optional[List[dict]]], int],
    summarize_tool_content: Optional[Callable[[str, int], str]],
) -> AgentRequest:
    """Finalize an existing context while preserving one owner of provider messages."""
    assembly.prefix_messages = [
        message for message in assembly.prefix_messages
        if message.get('role') != 'system'
        or message.get('content') not in _VISION_CAPABILITY_DIRECTIVES.values()
    ] + [{'role': 'system', 'content': _VISION_CAPABILITY_DIRECTIVES[supports_vision]}]
    tools = finalize_tools(selected_tools, registry_tools, supports_vision)
    budget_result = prune_context_assembly_to_token_target(
        assembly,
        context_limit,
        count_tokens,
        tools=tools,
        min_rounds=2,
        summarize_fn=summarize_tool_content,
        keep_current_image=supports_vision,
    )
    # 动态检索上下文（RAG / 记忆 / Plan / 提醒）改为尾注到最后一条 user 消息，
    # 避免作为尾部 role='system' 被 Anthropic 提升到顶层 system 打穿前缀缓存，也避免污染历史前缀。
    base_messages = list(assembly.prefix_messages)
    if assembly.summary_message is not None:
        base_messages.append(assembly.summary_message)
    base_messages.extend(flatten_context_rounds(assembly.history_rounds))
    dynamic_texts = []
    extra_non_system = []
    for section in assembly.dynamic_sections:
        for msg in section.messages:
            if msg.get('role') == 'system':
                text = str(msg.get('content') or '').strip()
                if text:
                    dynamic_texts.append(text)
            else:
                extra_non_system.append(msg)
    assembled_messages = append_ephemeral_context_to_last_user(base_messages, dynamic_texts)
    assembled_messages.extend(extra_non_system)
    return AgentRequest(
        messages=normalize_provider_messages(assembled_messages, is_reasoning_model),
        tools=tools,
        budget_result=budget_result,
    )