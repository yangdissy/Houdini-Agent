# -*- coding: utf-8 -*-
"""Provider protocol adapters used by AIClient."""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from houdini_agent.utils.provider_normalization import payload_temperature


def error_flags(message, exception_type=None):
    """Classify before discarding provider text. Only local labels leave the parser."""
    lower = message.lower()
    flags = []
    if "http 413" in lower:
        flags.append("body_limit")
    if "body_limit" in flags or any(term in lower for term in (
        "context_length_exceeded", "maximum context length", "max_tokens", "token limit",
        "too many tokens", "request too large", "payload too large", "context window", "input too long",
    )):
        flags.append("context")
    elif "HTTP 4" in message:
        flags.append("format")
    if "temperature" in lower or "only 1" in lower:
        flags.append("temperature")
    if ("http 400" in lower and "reasoning_effort" in lower and
            ("function tools with reasoning_effort" in lower or "does not support 'none'" in lower)):
        flags.append("reasoning")
    if "tool_call_id" in message or "tool_calls" in message:
        flags.append("unpaired")
    # An exception's display detail must not cause a new retry.
    reason = exception_type or message
    if any(term in reason for term in ("HTTP 502", "HTTP 503", "HTTP 529", "压缩失败", "no available")):
        flags.append("transient")
    elif any(term in reason for term in (
        "InvalidChunkLength", "ChunkedEncodingError", "Connection broken", "IncompleteRead",
        "ConnectionReset", "RemoteDisconnected", "连接错误", "连接中断",
    )):
        flags.append("native_transient")
    return flags


def provider_error(detail, source, status=None):
    """Never copy a provider message, response body or unknown code into history."""
    if type(status) is not int or not 100 <= status <= 599:
        status = None
    prefix = f"HTTP {status}" if status is not None else source
    text = str(detail)
    flags = error_flags(f"{prefix}: {text}")
    hint = {
        400: "请求参数无效，请检查模型和工具设置", 401: "身份验证失败，请检查凭据",
        403: "服务拒绝访问，请检查权限", 404: "请检查模型和服务地址",
        429: "请求受限，请检查额度或稍后再试",
    }.get(status, "服务请求失败，请检查服务状态和模型配置")
    if "model_endpoint_mismatch" in text:
        hint = "model_endpoint_mismatch，模型与服务地址不匹配"
    elif "max_output_tokens" in text:
        hint = "max_output_tokens，输出达到上限"
    elif "reasoning" in flags:
        hint = "模型不支持当前 reasoning_effort 配置"
    elif "context" in flags:
        hint = "请求体或上下文超限，请减少输入"
    elif "unpaired" in flags:
        hint = "请检查工具调用与回执配对"
    elif "temperature" in flags:
        hint = "请检查模型的温度设置"
    return {"type": "error", "error": f"{prefix}: {hint}", "error_flags": flags}


class AnthropicRequestAdapter:
    """Build Anthropic Messages protocol requests from OpenAI-shaped inputs."""

    VERSION = "2023-06-01"
    KIMI_USER_AGENT = "claude-code/0.1.0"

    def __init__(self, requires_temperature_one: Optional[Callable[[str], bool]] = None):
        # The optional argument is retained for caller compatibility.
        self._requires_temperature_one = requires_temperature_one

    def convert_messages(self, messages: List[Dict[str, Any]]) -> Tuple[str, List[Dict[str, Any]]]:
        system_text = ""
        anthropic_msgs: List[Dict[str, Any]] = []
        seen_non_system = False

        for msg in messages:
            role = msg.get("role", "")

            if role == "system":
                text = str(msg.get("content", "") or "")
                if not seen_non_system:
                    # 仅前导 system 消息放入顶层 system 字段，保持前缀缓存稳定
                    if text:
                        system_text += (("\n\n" if system_text else "") + text)
                elif text.strip():
                    # 非前导 system（如动态 RAG / 记忆 / 提醒）追加到尾部 user 消息，避免打穿 system 前缀缓存
                    tagged = f"<retrieved_context>\n{text.strip()}\n</retrieved_context>"
                    if anthropic_msgs and anthropic_msgs[-1]["role"] == "user":
                        last_content = anthropic_msgs[-1]["content"]
                        if isinstance(last_content, list):
                            last_content.append({"type": "text", "text": "\n\n" + tagged})
                        else:
                            sep = "\n\n" if str(last_content or "").strip() else ""
                            anthropic_msgs[-1]["content"] = f"{last_content or ''}{sep}{tagged}"
                    else:
                        anthropic_msgs.append({"role": "user", "content": tagged})
                continue

            seen_non_system = True

            if role == "user":
                content = msg.get("content", "")
                if isinstance(content, list):
                    anth_content = []
                    for part in content:
                        if part.get("type") == "text":
                            anth_content.append({"type": "text", "text": part["text"]})
                        elif part.get("type") == "image_url":
                            url = part.get("image_url", {}).get("url", "")
                            if url.startswith("data:"):
                                match = re.match(r"data:(image/\w+);base64,(.+)", url, re.DOTALL)
                                if match:
                                    anth_content.append({
                                        "type": "image",
                                        "source": {
                                            "type": "base64",
                                            "media_type": match.group(1),
                                            "data": match.group(2),
                                        },
                                    })
                            else:
                                anth_content.append({
                                    "type": "image",
                                    "source": {"type": "url", "url": url},
                                })
                    anthropic_msgs.append({"role": "user", "content": anth_content})
                else:
                    anthropic_msgs.append({"role": "user", "content": str(content or "")})
                continue

            if role == "assistant":
                content_blocks: List[Dict[str, Any]] = []
                for tb in (msg.get("thinking_blocks") or []):
                    if not isinstance(tb, dict):
                        continue
                    tb_type = tb.get("type")
                    if tb_type == "thinking" and tb.get("signature"):
                        content_blocks.append({
                            "type": "thinking",
                            "thinking": str(tb.get("thinking") or ""),
                            "signature": str(tb.get("signature")),
                        })
                    elif tb_type == "redacted_thinking" and tb.get("data"):
                        content_blocks.append({
                            "type": "redacted_thinking",
                            "data": str(tb.get("data")),
                        })
                text = msg.get("content")
                if text:
                    content_blocks.append({"type": "text", "text": str(text)})
                for tool_call in (msg.get("tool_calls") or []):
                    func = tool_call.get("function", {})
                    try:
                        input_obj = json.loads(func.get("arguments", "{}"))
                    except (json.JSONDecodeError, ValueError):
                        input_obj = {}
                    content_blocks.append({
                        "type": "tool_use",
                        "id": tool_call.get("id", ""),
                        "name": func.get("name", ""),
                        "input": input_obj,
                    })
                if not content_blocks:
                    content_blocks.append({"type": "text", "text": ""})
                anthropic_msgs.append({"role": "assistant", "content": content_blocks})
                continue

            if role == "tool":
                tool_result_block = {
                    "type": "tool_result",
                    "tool_use_id": msg.get("tool_call_id", ""),
                    "content": str(msg.get("content", "")),
                }
                if anthropic_msgs and anthropic_msgs[-1]["role"] == "user":
                    last_content = anthropic_msgs[-1]["content"]
                    if isinstance(last_content, list):
                        last_content.append(tool_result_block)
                    else:
                        anthropic_msgs[-1]["content"] = [
                            {"type": "text", "text": last_content},
                            tool_result_block,
                        ]
                else:
                    anthropic_msgs.append({
                        "role": "user",
                        "content": [tool_result_block],
                    })
                continue

        if anthropic_msgs and anthropic_msgs[0]["role"] == "assistant":
            anthropic_msgs.insert(0, {"role": "user", "content": "请继续。"})

        # All outgoing blocks were allocated above. Grow each run in place
        # instead of copying the entire prefix for every adjacent turn.
        def blocks(message):
            content = message["content"]
            return content if isinstance(content, list) else [{"type": "text", "text": content}]

        merged: List[Dict[str, Any]] = []
        for message in anthropic_msgs:
            if merged and merged[-1]["role"] == message["role"]:
                previous = merged[-1]
                previous["content"] = blocks(previous)
                previous["content"].extend(blocks(message))
            else:
                merged.append(message)

        return system_text, merged

    @staticmethod
    def convert_tools(tools: List[dict]) -> List[dict]:
        if not tools:
            return []
        anthropic_tools = []
        for tool in tools:
            func = tool.get("function", tool)
            anthropic_tools.append({
                "name": func.get("name", ""),
                "description": func.get("description", ""),
                "input_schema": func.get("parameters", {"type": "object", "properties": {}}),
            })
        return anthropic_tools

    def build_payload(
        self,
        messages: List[Dict[str, Any]],
        model: str,
        provider: str,
        temperature: Optional[float],
        max_tokens: Optional[int],
        tools: Optional[List[dict]],
        tool_choice: str,
        enable_thinking: bool,
        stream: bool,
        reasoning_effort: Optional[str] = None,
    ) -> Dict[str, Any]:
        system_text, anth_messages = self.convert_messages(messages)
        resolved_max_tokens = max_tokens or 16384
        payload: Dict[str, Any] = {
            "model": model,
            "messages": anth_messages,
            "max_tokens": resolved_max_tokens,
        }
        if stream:
            payload["stream"] = True

        resolved_temperature = payload_temperature(model, temperature)
        if enable_thinking:
            # Anthropic 要求启用 thinking 时 temperature 必须为 1（不能传 0.17 等自定义值）
            if resolved_temperature != 1:
                payload["temperature"] = 1.0
            else:
                payload["temperature"] = resolved_temperature
        elif resolved_temperature is not None:
            payload["temperature"] = resolved_temperature

        if system_text:
            payload["system"] = system_text

        from .reasoning_effort import level_for_request
        effort = level_for_request(provider, model, reasoning_effort)
        if provider == "kimi_coding" and effort:
            if effort == "off":
                payload["thinking"] = {"type": "disabled"}
            elif effort != "default":
                payload["thinking"] = {"type": "adaptive"}
                payload["output_config"] = {"effort": effort}
        elif enable_thinking:
            if (provider or "").lower() == "kimi_coding":
                budget_tokens = min(resolved_max_tokens, 10000)
            else:
                # Anthropic 原生协议要求 max_tokens > budget_tokens（且 budget_tokens >= 1024）
                if resolved_max_tokens <= 1024:
                    budget_tokens = 1024
                    payload["max_tokens"] = budget_tokens + 1024
                else:
                    budget_tokens = min(10000, max(1024, resolved_max_tokens - 1024))
            payload["thinking"] = {"type": "enabled", "budget_tokens": budget_tokens}

        if tools:
            payload["tools"] = self.convert_tools(tools)
            tool_choice_payload = self.convert_tool_choice(tool_choice)
            if tool_choice_payload:
                payload["tool_choice"] = tool_choice_payload

        self._apply_anthropic_cache_control(payload)

        return payload

    @staticmethod
    def _apply_anthropic_cache_control(payload: Dict[str, Any]) -> None:
        """为 Anthropic Messages API 挂载 prompt caching 断点（最多 4 个 ephemeral 断点）。

        1. system 块（缓存系统提示词）
        2. tools[-1]（缓存全部工具定义）
        3. messages[-1] 最后一个非 thinking / 非空内容块
        4. messages[-3]（若对话 >= 3 条，提供滑动命中锚点）
        """
        ephemeral = {"type": "ephemeral"}

        # 1. System prompt breakpoint
        sys_val = payload.get("system")
        if isinstance(sys_val, str) and sys_val.strip():
            payload["system"] = [{
                "type": "text",
                "text": sys_val,
                "cache_control": dict(ephemeral),
            }]
        elif isinstance(sys_val, list) and sys_val:
            last_sys = sys_val[-1]
            if isinstance(last_sys, dict) and last_sys.get("type") == "text" and last_sys.get("text"):
                last_sys["cache_control"] = dict(ephemeral)

        # 2. Tools breakpoint
        tools_val = payload.get("tools")
        if isinstance(tools_val, list) and tools_val:
            last_tool = tools_val[-1]
            if isinstance(last_tool, dict):
                last_tool["cache_control"] = dict(ephemeral)

        # 3 & 4. Conversation history breakpoints (skip thinking / empty text blocks)
        def _mark_msg(msg: dict) -> bool:
            content = msg.get("content")
            if isinstance(content, str):
                if not content.strip():
                    return False
                msg["content"] = [{
                    "type": "text",
                    "text": content,
                    "cache_control": dict(ephemeral),
                }]
                return True
            if isinstance(content, list):
                for blk in reversed(content):
                    if not isinstance(blk, dict):
                        continue
                    btype = blk.get("type", "")
                    if btype in ("thinking", "redacted_thinking"):
                        continue
                    if btype == "text" and not str(blk.get("text") or "").strip():
                        continue
                    blk["cache_control"] = dict(ephemeral)
                    return True
            return False

        msgs = payload.get("messages")
        if isinstance(msgs, list) and msgs:
            _mark_msg(msgs[-1])
            if len(msgs) >= 3:
                _mark_msg(msgs[-3])

    @staticmethod
    def convert_tool_choice(tool_choice: str) -> Optional[Dict[str, str]]:
        if tool_choice == "auto":
            return {"type": "auto"}
        if tool_choice == "none":
            return {"type": "none"}
        if tool_choice == "required":
            return {"type": "any"}
        return None

    def build_headers(self, api_key: str, provider: str, stream: bool) -> Dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": self.VERSION,
        }
        if stream:
            headers["Accept"] = "text/event-stream"
        if provider == "kimi_coding":
            headers["User-Agent"] = self.KIMI_USER_AGENT
        return headers

    def normalize_response(self, response_obj: Dict[str, Any], parse_usage: Callable[[dict], Dict[str, Any]]) -> Dict[str, Any]:
        content_text = ""
        tool_calls_list = []
        thinking_blocks = []
        for block in response_obj.get("content", []):
            btype = block.get("type")
            if btype == "text":
                content_text += block.get("text", "")
            elif btype == "thinking" and block.get("signature"):
                thinking_blocks.append({
                    "type": "thinking",
                    "thinking": str(block.get("thinking") or ""),
                    "signature": str(block.get("signature")),
                })
            elif btype == "redacted_thinking" and block.get("data"):
                thinking_blocks.append({
                    "type": "redacted_thinking",
                    "data": str(block.get("data")),
                })
            elif btype == "tool_use":
                tool_calls_list.append({
                    "id": block.get("id", ""),
                    "type": "function",
                    "function": {
                        "name": block.get("name", ""),
                        "arguments": json.dumps(block.get("input", {}), ensure_ascii=False),
                    },
                })

        stop_reason = response_obj.get("stop_reason", "end_turn")
        finish = self.normalize_stop_reason(stop_reason)

        result = {
            "ok": True,
            "content": content_text or None,
            "tool_calls": tool_calls_list or None,
            "finish_reason": finish,
            "usage": parse_usage(response_obj.get("usage", {})),
            "raw": response_obj,
        }
        if thinking_blocks:
            result["thinking_blocks"] = thinking_blocks
        return result

    @staticmethod
    def normalize_stop_reason(stop_reason: Optional[str]) -> str:
        if stop_reason == "end_turn":
            return "stop"
        if stop_reason == "tool_use":
            return "tool_calls"
        return stop_reason or "stop"


class AnthropicStreamEventParser:
    """Normalize Anthropic SSE events into AIClient stream chunks."""

    def __init__(self, parse_usage: Callable[[dict], Dict[str, Any]], enable_thinking: bool):
        self._parse_usage = parse_usage
        self._enable_thinking = enable_thinking
        self._content_blocks: Dict[int, Dict[str, Any]] = {}
        self._tool_args_acc: Dict[int, str] = {}
        self._raw_usage: Dict[str, Any] = {}
        self._pending_usage: Dict[str, Any] = {}
        self._last_stop_reason: Optional[str] = None
        self._got_thinking = False

    @property
    def pending_usage(self) -> Dict[str, Any]:
        return self._pending_usage

    @property
    def last_stop_reason(self) -> Optional[str]:
        return self._last_stop_reason

    @property
    def has_open_tool_block(self) -> bool:
        return bool(self._tool_args_acc)

    def process_event(self, event_type: str, data_str: str) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []

        try:
            data = json.loads(data_str)
        except json.JSONDecodeError:
            return results

        ev_type = data.get("type", event_type)

        if ev_type == "message_start":
            msg = data.get("message", {})
            usage = msg.get("usage", {})
            if isinstance(usage, dict) and usage:
                self._raw_usage = dict(usage)
                self._pending_usage = self._parse_usage(self._raw_usage)

        elif ev_type == "content_block_start":
            idx = data.get("index", 0)
            block = data.get("content_block", {})
            btype = block.get("type", "text")
            self._content_blocks[idx] = {
                "type": btype,
                "id": block.get("id", ""),
                "name": block.get("name", ""),
                "thinking": str(block.get("thinking") or "") if btype == "thinking" else "",
                "signature": str(block.get("signature") or "") if btype == "thinking" else "",
                "data": str(block.get("data") or "") if btype == "redacted_thinking" else "",
            }
            if btype == "tool_use":
                self._tool_args_acc[idx] = ""
                self._content_blocks[idx]["input"] = block.get("input", {})

        elif ev_type == "content_block_delta":
            idx = data.get("index", 0)
            delta = data.get("delta", {})
            delta_type = delta.get("type", "")
            block_info = self._content_blocks.get(idx, {})

            if delta_type == "text_delta":
                text = delta.get("text", "")
                if text:
                    results.append({"type": "content", "content": text})

            elif delta_type == "thinking_delta":
                thinking = delta.get("thinking", "")
                if thinking:
                    self._got_thinking = True
                    if idx in self._content_blocks:
                        self._content_blocks[idx]["thinking"] = (
                            self._content_blocks[idx].get("thinking", "") + thinking
                        )
                    if self._enable_thinking:
                        results.append({"type": "thinking", "content": thinking})

            elif delta_type == "signature_delta":
                signature = delta.get("signature", "")
                if signature and idx in self._content_blocks:
                    self._content_blocks[idx]["signature"] = (
                        self._content_blocks[idx].get("signature", "") + signature
                    )

            elif delta_type == "input_json_delta":
                partial = delta.get("partial_json", "")
                if partial and idx in self._tool_args_acc:
                    self._tool_args_acc[idx] += partial
                    tool_name = block_info.get("name", "")
                    if tool_name:
                        results.append({
                            "type": "tool_args_delta",
                            "index": idx,
                            "name": tool_name,
                            "delta": partial,
                            "accumulated": self._tool_args_acc[idx],
                        })

        elif ev_type == "content_block_stop":
            idx = data.get("index", 0)
            block_info = self._content_blocks.pop(idx, {})
            btype = block_info.get("type")
            if btype == "tool_use":
                results.append({
                    "type": "tool_call",
                    "tool_call": {
                        "id": block_info.get("id", ""),
                        "type": "function",
                        "function": {
                            "name": block_info.get("name", ""),
                            "arguments": self._tool_args_acc.pop(idx) or json.dumps(block_info["input"]),
                        },
                    },
                })
            elif btype == "thinking" and block_info.get("signature"):
                results.append({
                    "type": "thinking_block",
                    "block": {
                        "type": "thinking",
                        "thinking": block_info.get("thinking", ""),
                        "signature": block_info.get("signature", ""),
                    },
                })
            elif btype == "redacted_thinking" and block_info.get("data"):
                results.append({
                    "type": "thinking_block",
                    "block": {
                        "type": "redacted_thinking",
                        "data": block_info.get("data", ""),
                    },
                })

        elif ev_type == "message_delta":
            delta = data.get("delta", {})
            self._last_stop_reason = delta.get("stop_reason")
            usage = data.get("usage", {})
            if isinstance(usage, dict) and usage:
                # Anthropic message_delta.usage 是累计总数而非增量，取较大值合并后再统一解析，避免 2x 重复计数
                for key, value in usage.items():
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        prev = self._raw_usage.get(key)
                        if isinstance(prev, (int, float)) and not isinstance(prev, bool):
                            self._raw_usage[key] = max(prev, value)
                        else:
                            self._raw_usage[key] = value
                    elif isinstance(value, dict):
                        prev = self._raw_usage.get(key)
                        merged_sub = dict(prev) if isinstance(prev, dict) else {}
                        for sk, sv in value.items():
                            if isinstance(sv, (int, float)) and not isinstance(sv, bool):
                                sprev = merged_sub.get(sk)
                                merged_sub[sk] = max(sprev, sv) if isinstance(sprev, (int, float)) and not isinstance(sprev, bool) else sv
                            else:
                                merged_sub[sk] = sv
                        self._raw_usage[key] = merged_sub
                    elif value is not None:
                        self._raw_usage[key] = value
                self._pending_usage = self._parse_usage(self._raw_usage)

        elif ev_type == "message_stop":
            results.append({
                "type": "done",
                "finish_reason": self.finish_reason(),
                "usage": self._pending_usage,
            })

        elif ev_type == "error":
            results.append(provider_error(data.get("error") or data, "Anthropic"))

        return results

    def finish_reason(self) -> str:
        if self._last_stop_reason == "max_tokens":
            return "length"
        return AnthropicRequestAdapter.normalize_stop_reason(self._last_stop_reason)
