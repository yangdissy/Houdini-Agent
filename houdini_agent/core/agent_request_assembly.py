# -*- coding: utf-8 -*-
"""Pure-ish assembly of provider messages and tool schemas for an agent request."""

import copy
import json
import re
import threading
import uuid
import time

from dataclasses import dataclass
from typing import Callable, Dict, FrozenSet, List, Optional, Sequence, Tuple

from .visual_acceptance import CAPTURE_TOOLS, CapturePermission
from houdini_agent.utils.token_optimizer import (
    ContextAssembly,
    ContextPruneResult,
    DynamicContextSection,
    InternalPrompt,
    join_internal_rounds,
    TokenOptimizer,
    build_context_assembly,
    compress_old_round_tool_results,
    flatten_context_rounds,
    plan_context_rounds,
    prune_context_assembly_to_token_target,
)


_INTERNAL_FIELDS = frozenset({
    '_reply_content', '_tool_summary', '_operation', 'thinking',
    'python_shells', 'system_shells',
})

_VISION_CAPABILITY_DIRECTIVES: Dict[bool, str] = {
    True: 'Current Model Vision Capability: supports_vision=true.',
    False: 'Current Model Vision Capability: supports_vision=false.',
}


@dataclass
class AgentRequest:
    """The authoritative provider payload produced by request assembly."""

    messages: List[dict]
    tools: List[dict]
    budget_result: ContextPruneResult
    retained_dynamic_sections: FrozenSet[str] = frozenset()


class ToolExposureState:
    """Own one run's permission-filtered, bounded provider tool schemas."""

    _DESCRIPTION_LIMIT = 200

    def __init__(self, registry, initial_tools: Sequence[dict], mode: str = "agent",
                 use_web: bool = True, supports_vision: bool = True,
                 max_schema_tokens: int = 16000, record_event=None, allow_capture: bool = True,
                 capture_permission: Optional[CapturePermission] = None, hom_route: str = "native",
                 yolo_mode: bool = False, required_tools: Sequence[str] = (), denied_effects=(),
                 allow_history: bool = False, run_state=None):
        self.registry = registry
        self._run_state = run_state
        self.batch_review = None
        self.review_evidence = None
        self.read_only_review = False
        self.proposal_context = None
        self._allow_history = allow_history
        self._denied_effects = frozenset(denied_effects)
        self.yolo_mode = yolo_mode is True and mode in ('agent', 'plan_planning', 'plan_executing')
        self._preferred = {"hom": "execute_python", "probe": "run_isolated_probe", "artist": "inspect_fx_controls"}.get(hom_route)
        self.mode = mode
        self.use_web = use_web
        self.supports_vision = supports_vision
        # None preserves legacy unscoped callers. An explicit empty scope must
        # stay empty through dependency expansion, discovery, and gate retries.
        self.capture_permission = capture_permission if allow_capture else CapturePermission(frozenset(), False)
        self.max_schema_tokens = max_schema_tokens
        self._record_event = record_event
        self._lock = threading.RLock()
        self._issued_discoveries = set()
        self._counter = TokenOptimizer().calculate_message_tokens
        initial_names = {tool.get("function", {}).get("name", "") for tool in initial_tools}
        initial_names = registry._expand_tool_dependencies(initial_names)
        self._names = [meta["name"] for meta in registry.list_all()
                       if meta["name"] in initial_names and self._allowed(meta["name"])]
        required = registry._expand_tool_dependencies(set(required_tools))
        if required.difference(self._names):
            raise ValueError("Required tools or dependencies are unavailable for this request")
        required.add("search_tool_contracts")
        if mode == "plan_planning":
            required.update(("create_plan", "ask_question"))
        elif mode == "plan_executing":
            required.add("update_plan_step")
        self._pinned = registry._expand_tool_dependencies(required)
        initial_tokens = self._counter([], tools=self.snapshot())
        if initial_tokens > self.max_schema_tokens:
            self._names, tokens = self._fit(self._names, self._pinned, initial=True)
            self._record({"event_type": "tool_exposure", "action": "initial_budget_fallback",
                          "initial_schema_tokens": initial_tokens, "max_schema_tokens": self.max_schema_tokens,
                          "schema_tokens": tokens, "retained_tools": list(self._names)})
            if "search_tool_contracts" not in self._names:
                raise ValueError("Initial tool schemas exceed the request tool budget and tool discovery is unavailable")
            if tokens > self.max_schema_tokens:
                raise ValueError(f"The minimum tool schemas exceed the request tool budget ({tokens} > {self.max_schema_tokens})")

    def _fit(self, available, required, *, initial=False):
        """Keep explicit loads intact. Refill only with permitted route groups that fit."""
        names = [name for name in available if name in required]
        tokens = self._counter([], tools=self._schemas(names))
        optional = [self._preferred]
        # After discovery the next request must also carry the search call
        # and its result. Don't refill that space with speculative FX tools.
        if initial and self._preferred == "inspect_fx_controls":
            optional.extend(("inspect_frame_range_risk", "cook_sample_frames", "capture_viewport",
                             "fx_versions", "build_fx_branch", "build_fx_study", "revise_fx_layer",
                             "preview_fx_motion", "preview_fx_versions", "execute_python"))
        for name in optional:
            if name not in available or name in names or tokens >= self.max_schema_tokens:
                continue
            group = self.registry._expand_tool_dependencies({name})
            if group.issubset(available):
                candidate = names + [n for n in available if n in group and n not in names]
                cost = self._counter([], tools=self._schemas(candidate))
                if cost <= self.max_schema_tokens:
                    names, tokens = candidate, cost
        return names, tokens

    def _allowed(self, name: str) -> bool:
        if name == "undo_redo" and not self._allow_history:
            return False
        if self.yolo_mode and name == "ask_question":
            return False
        if self.registry.policy.error or not self.registry.is_tool_allowed_in_mode(name, self.mode):
            return False
        if self._denied_effects:
            from .turn_constraints import conflicts
            if conflicts(name, None, self.registry.get_meta(name), self._denied_effects):
                return False
        if name in CAPTURE_TOOLS and self.capture_permission is not None:
            if name not in self.capture_permission.allowed_tools:
                return False
        if not self.use_web and name in {"web_search", "fetch_webpage"}:
            return False
        return self.supports_vision or name not in ("visual_review", "capture_network", "visual_trial", "preview_fx_motion", "preview_fx_versions")

    def _schemas(self, names: Sequence[str]) -> List[dict]:
        from houdini_agent.utils.ultra_optimizer import UltraOptimizer

        schemas = [self.registry.get_meta(name).schema for name in names if self._allowed(name)]
        tools = UltraOptimizer.optimize_tool_definitions(schemas)
        for tool in tools:
            function = tool["function"]
            if self._preferred and function["name"] == self._preferred:
                hint = ("For an authorized complex edit, prefer one checked HOM script. "
                        if self._preferred == "execute_python" else
                        "For existing FX, trace the output and constraints before editing. "
                        if self._preferred == "inspect_fx_controls" else
                        "For supported experiments, prefer a synthetic check without editing the current HIP. ")
                function["description"] = hint + function.get("description", "")
        return finalize_tools(tools, [], self.supports_vision)

    def snapshot(self) -> List[dict]:
        with self._lock:
            return self._schemas(self._names)

    def sole_edit_group(self) -> frozenset:
        """Only narrow an unambiguous edit with discovery and all its helpers available."""
        names = self.exposed_names()
        if "search_tool_contracts" in names and len(names) > 1:
            edits = {name for name in names if self.registry.get_meta(name).mutating}
            if len(edits) == 1:
                group = self.registry._expand_tool_dependencies(edits)
                if group.issubset(names) and names - group - self._pinned:
                    return frozenset(group)
        return frozenset()

    def drop_optional(self, *, keep=frozenset()) -> List[dict]:
        """Release preselection without losing a load or restoring a revoked tool."""
        with self._lock:
            keep = self._pinned | keep
            self._names = [name for name in self._names if name in keep and self._allowed(name)]
            return self._schemas(self._names)

    def exposed_names(self) -> frozenset:
        with self._lock:
            return frozenset(self._names)

    def pause_writes(self):
        """Revoke existing schemas as well as future discovery for this run."""
        with self._lock:
            self._denied_effects |= {"*", "create_plan"}
            self._names = [name for name in self._names if self._allowed(name)]

    def restrict_batch_review(self, messages, history):
        """On overflow, retire only the completed write. Keep its calls, results and read dependencies."""
        from .turn_constraints import covers_creation_request, proposal_conflict

        evidence = self.review_evidence
        text = (self.proposal_context or {}).get("user_message", "")
        if (self.mode != "agent" or self._run_state is None or not messages or not history
                or evidence is None or not evidence.writes == evidence.executed == 1
                or evidence.uncertain or evidence.checks or not evidence.last_read
                or (evidence.last_write or {}).get("tool") != "create_nodes_batch"
                or not covers_creation_request(text, history[-1])):
            return False
        corrected = False
        for call in history[:-1]:
            name, result = call["tool_name"], call["result"]
            if name == "search_tool_contracts" and result.get("success") is True:
                continue
            # Reproduce the local preflight denial. A stop, cancellation, uncertain
            # result or a receipt with additional effects is not a correction.
            if name != "create_nodes_batch" or not isinstance(call.get("arguments"), dict):
                return False
            reason = proposal_conflict(name, dict(call["arguments"]), {"user_message": text})
            if not reason or result != dict(success=False, error_code="policy_denied",
                                            execution_stage="not_started", error=reason):
                return False
            corrected = True
        last = messages[-1]
        review = (last.get("role") == "user" and self.batch_review is not None
                  and last.get("content") is self.batch_review)
        # A correction can exhaust the window one packet before the host review.
        if not review and not (corrected and last.get("role") == "tool" and last.get("tool_call_id")
                               and last["tool_call_id"] == history[-1].get("tool_call_id")):
            return False
        with self._lock:
            if "create_nodes_batch" not in self._names:
                return False
            readonly = set(self._names) - {"create_nodes_batch"}
            if not all(self.registry.is_tool_allowed_in_mode(n, "ask") and not self.registry.get_meta(n).mutating
                       for n in readonly):
                return False
            self._run_state.inherited_limits |= {"*", "create_plan"}
            self.pause_writes()
            if set(self._names) != readonly:
                return False
            self.read_only_review = True
            if review:
                messages[-1] = dict(last, content=evidence.review_prompt(read_only=True))
            self.batch_review = None
            return True

    def load(self, query: str = "", tags=None, mode: str = "", limit: int = 5) -> dict:
        if mode and mode != self.mode:
            return {"success": False, "error": "Discovery cannot change the host execution mode"}
        exact = str(query or "").strip()
        if self.registry.has_tool(exact) and not self._allowed(exact):
            return {"success": False, "error": "Requested tool is unavailable for this turn"}
        contracts = self.registry.search_contracts(query=query, mode=self.mode, tags=set(tags or ()), limit=min(20, max(1, limit)), enabled_only=True)
        with self._lock:
            matches = [contract for contract in contracts if self._allowed(contract["name"])]
            if not matches:
                return {"success": False, "error": "No enabled, permitted tools match this query"}
            requested = self.registry._expand_tool_dependencies({contract["name"] for contract in matches})
            added = [meta["name"] for meta in self.registry.list_all()
                     if meta["name"] in requested and meta["name"] not in self._names and self._allowed(meta["name"])]
            candidate = [name for name in self._names if self._allowed(name)] + added
            if not requested.issubset(candidate) and any(match["mutating"] for match in matches):
                return {"success": False, "error": "Required tool dependencies are unavailable for this turn"}
            tokens = self._counter([], tools=self._schemas(candidate))
            if tokens > self.max_schema_tokens:
                candidate, tokens = self._fit(candidate, self._pinned | requested)
                if tokens > self.max_schema_tokens:
                    return {"success": False,
                            "error": f"Required tool schemas and dependencies exceed the tool budget "
                                     f"({tokens} > {self.max_schema_tokens}). No additional tools loaded.",
                            "error_code": "tool_schema_budget", "required_schema_tokens": tokens,
                            "max_schema_tokens": self.max_schema_tokens}
            removed = [name for name in self._names if name not in candidate]
            self._pinned.update(requested)
            self._names = candidate
        changes = {"loaded_tools": added, "schema_count": len(candidate), "schema_tokens": tokens}
        if removed:
            changes["evicted_tools"] = removed
        self._record({"event_type": "tool_exposure", "action": "load", **changes})
        receipt = {
            "matches": [{"name": contract["name"],
                         "description": contract["schema"]["function"].get("description", "")[:self._DESCRIPTION_LIMIT]}
                        for contract in matches],
            **changes,
            "available": "Loaded tools are callable in the next model request, not in this response.",
        }
        # Attest only the exact structured payload issued by this run, before hooks or formatting.
        with self._lock:
            self._issued_discoveries.add(json.dumps(receipt, ensure_ascii=False))
        return {"success": True, "result": receipt}

    def compact_discoveries(self, messages, tools, receipts, *, include_previews=False):
        """Omit only exact duplicates of live definitions or their canonical previews."""
        live = {t["function"]["name"]: t["function"] for t in self.snapshot()}
        descriptions = {}
        for tool in tools:
            fn = tool["function"]
            name = fn["name"]
            unique = name not in descriptions and live.get(name) == fn
            full = fn.get("description", "") if unique else ""
            descriptions[name] = full[:self._DESCRIPTION_LIMIT] if include_previews else full
        packet = list(messages)
        for i, message in enumerate(messages):
            if message.get("role") != "tool":
                continue
            content = message.get("content")
            original = receipts.get(message.get("tool_call_id"))
            if not original or not isinstance(content, str) or content is not original["content"]:
                continue
            # The formatter may append instructions after the single JSON line.
            line, newline, tail = content.partition("\n")
            if line not in self._issued_discoveries:
                continue
            data = json.loads(line)
            changed = False
            for match in data["matches"]:
                if match["description"] and descriptions.get(match["name"]) == match["description"]:
                    del match["description"]
                    changed = True
            if changed:
                separators = (",", ":") if include_previews else None
                compact = json.dumps(data, ensure_ascii=False, separators=separators)
                packet[i] = dict(message, content=compact + newline + tail)
        return packet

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

    def record_fx_review(self, action, **fields):
        """Record decisions and quality flags only, never arguments, paths or image bytes."""
        self._record(dict(fields, event_type="fx_review", action=action))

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
            content = clean_user_content(msg.get('content'))
            if isinstance(content, list) and not (idx == last_user_idx and supports_vision):
                text_parts = [
                    part.get('text', '') for part in content
                    if isinstance(part, dict) and part.get('type') == 'text'
                ]
                normalized.append({
                    'role': 'user',
                    'content': '\n'.join(text for text in text_parts if text) or image_placeholder,
                })
            elif content is not msg.get('content'):
                normalized.append(dict(msg, content=content))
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


def clean_user_content(content):
    """Strip prior retrievals from text and multimodal turns without copying images."""
    if not isinstance(content, list):
        return strip_ephemeral_context(content)
    parts = []
    changed = False
    for part in content:
        if isinstance(part, dict) and part.get('type') == 'text':
            text = part.get('text', '')
            cleaned = strip_ephemeral_context(text)
            if not cleaned:
                changed = True
                continue
            if cleaned != text:
                changed = True
                part = dict(part, text=cleaned)
        parts.append(part)
    return parts if changed else content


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
        normalized.append(InternalPrompt(clean_msg) if msg.get("_agent_internal") is True else clean_msg)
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
        if tool_name in ('visual_review', 'capture_network', 'visual_trial', 'preview_fx_motion', 'preview_fx_versions'):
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
    assembly = build_context_assembly(
        prefix_messages=list(prefix_messages),
        history_messages=list(history_messages),
        dynamic_sections=list(dynamic_sections),
    )
    join_internal_rounds(assembly.history_rounds)
    return assembly


def render_context(
    assembly: ContextAssembly,
    supports_vision: bool,
    is_reasoning_model: bool,
) -> Tuple[List[dict], FrozenSet[str]]:
    """Render provider messages and identify the dynamic sections included in them."""
    base_messages = [
        message for message in assembly.prefix_messages
        if message.get('role') != 'system'
        or message.get('content') not in _VISION_CAPABILITY_DIRECTIVES.values()
    ] + [{'role': 'system', 'content': _VISION_CAPABILITY_DIRECTIVES[supports_vision]}]
    # 动态检索上下文（RAG / 记忆 / Plan / 提醒）改为尾注到最后一条 user 消息，
    # 避免作为尾部 role='system' 被 Anthropic 提升到顶层 system 打穿前缀缓存，也避免污染历史前缀。
    if assembly.summary_message is not None:
        base_messages.append(assembly.summary_message)
        if assembly.operation_note:
            base_messages.extend([dict(role="user", content=assembly.operation_note),
                                  dict(role="assistant", content="历史仅供核对，不授权重放。")])
    base_messages.extend(flatten_context_rounds(assembly.history_rounds))
    dynamic_texts = []
    extra_non_system = []
    retained_sections = set()
    for section in assembly.dynamic_sections:
        for msg in section.messages:
            if msg.get('role') == 'system':
                text = str(msg.get('content') or '').strip()
                if not text:
                    continue
                dynamic_texts.append(text)
            else:
                extra_non_system.append(msg)
            retained_sections.add(section.name)
    assembled_messages = append_ephemeral_context_to_last_user(base_messages, dynamic_texts)
    assembled_messages.extend(extra_non_system)
    return normalize_provider_messages(assembled_messages, is_reasoning_model), frozenset(retained_sections)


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
    def render(current: ContextAssembly) -> List[dict]:
        messages, _ = render_context(current, supports_vision, is_reasoning_model)
        return messages

    def count_round(messages):
        return count_tokens(normalize_provider_messages(messages, is_reasoning_model), None)

    additive = getattr(count_tokens, '__func__', None) is TokenOptimizer.calculate_message_tokens
    tools = finalize_tools(selected_tools, registry_tools, supports_vision)
    budget_result = prune_context_assembly_to_token_target(
        assembly,
        context_limit,
        count_tokens,
        tools=tools,
        min_rounds=2,
        summarize_fn=summarize_tool_content,
        keep_current_image=supports_vision,
        render_messages=render,
        count_round_tokens=count_round if additive else None,
    )
    messages, retained_sections = render_context(assembly, supports_vision, is_reasoning_model)
    return AgentRequest(
        messages=messages,
        tools=tools,
        budget_result=budget_result,
        retained_dynamic_sections=retained_sections,
    )
