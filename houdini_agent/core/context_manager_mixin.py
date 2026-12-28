# -*- coding: utf-8 -*-
"""Context/message/token/RAG/URL helpers for AITab."""

import re

from houdini_agent.qt_compat import QtCore
from houdini_agent.ui.i18n import tr
from houdini_agent.utils.token_optimizer import (
    compress_old_round_tool_results,
    flatten_context_rounds,
    message_content_text,
    plan_context_rounds,
)


class ContextManagerMixin:
    """上下文管理：消息交替修复、伪造工具清理、压缩、RAG、URL 处理。"""


    # ------------------------------------------------------------------
    # 伪造工具调用检测
    # ------------------------------------------------------------------
    # 所有注册的工具名称（用于检测伪造）
    _ALL_TOOL_NAMES = (
        'create_wrangle_node|get_network_structure'
        '|get_node_parameters|get_parameter_schema|inspect_node|set_node_parameter|create_node|create_nodes_batch'
        '|connect_nodes|cook_node|get_node_connections|suggest_connection|preview_node_operation'
        '|create_named_null|validate_node_network|delete_node|search_node_types|semantic_search_nodes'
        '|list_children|find_nodes|get_geometry_summary|temporary_auto_validate_geometry|get_scene_snapshot|read_selection|set_display_flag|set_update_mode'
        '|copy_node|batch_set_parameters|save_hip|undo_redo'
        '|web_search|fetch_webpage|search_local_doc|get_houdini_node_doc'
        '|execute_python|execute_shell|check_errors|add_todo|update_todo'
        '|verify_network|run_skill|list_skills'
        '|layout_nodes|preview_layout_nodes'
        '|perf_start_profile|perf_stop_and_report'
    )
    _FAKE_TOOL_PATTERNS = re.compile(
        r'^\[(?:ok|err)\]\s*(?:' + _ALL_TOOL_NAMES + r')\s*[:\uff1a]',
        re.MULTILINE | re.IGNORECASE,
    )

    @staticmethod
    def _split_and_compress_assistant(content: str, max_reply: int = 1500) -> str:
        """分离工具摘要和 AI 回复并智能压缩
        
        用于旧格式 assistant 消息（没有 _reply_content 字段），
        尝试将 [工具执行结果] 段落和后续 AI 回复分开，
        压缩工具部分、保留回复部分。
        """
        # 查找工具结果段落结尾
        if '[工具执行结果]' not in content and '[工具结果]' not in content and '[Tool Result]' not in content:
            # 没有工具摘要，直接截断
            return content[:max_reply] + ('...' if len(content) > max_reply else '')
        
        # 找到最后一行 [ok] 或 [err]
        last_tool_line = max(content.rfind('\n[ok]'), content.rfind('\n[err]'))
        if last_tool_line <= 0:
            return content[:max_reply] + ('...' if len(content) > max_reply else '')
        
        # 找到该行结束位置
        next_nl = content.find('\n', last_tool_line + 1)
        if next_nl <= 0 or next_nl >= len(content) - 5:
            return content[:max_reply] + ('...' if len(content) > max_reply else '')
        
        tool_text = content[:next_nl]
        reply_text = content[next_nl:].strip()
        
        # 压缩工具部分
        tool_lines = tool_text.strip().split('\n')
        if len(tool_lines) > 6:
            tool_text = '\n'.join(tool_lines[:1] + tool_lines[-4:]) + f'\n... {len(tool_lines)-1} calls'
        elif len(tool_text) > 500:
            tool_text = tool_text[:500] + '...'
        
        # 保留回复部分
        if reply_text:
            reply_text = reply_text[:max_reply] + ('...' if len(reply_text) > max_reply else '')
        
        return tool_text + '\n\n' + reply_text if reply_text else tool_text

    @staticmethod
    def _fix_message_alternation(messages: list) -> list:
        """Merge adjacent prose, keeping tool calls, results and system messages separate."""
        if not messages:
            return messages
        fixed = [messages[0]]
        for msg in messages[1:]:
            prev = fixed[-1]
            role = msg.get('role')
            if (role not in ('user', 'assistant') or role != prev.get('role')
                    or role == 'assistant' and (prev.get('tool_calls') or msg.get('tool_calls'))):
                fixed.append(msg)
                continue

            contents = (prev.get('content'), msg.get('content'))
            text = '\n\n'.join(message_content_text(part) for part in contents)
            merged = dict(prev, content=text)
            if any(isinstance(part, list) for part in contents):
                text = text.strip()
                blocks = [{'type': 'text', 'text': text}] if text else []
                for parts in contents:
                    if isinstance(parts, list):
                        blocks.extend(p for p in parts if isinstance(p, dict) and p.get('type') == 'image_url')
                merged['content'] = blocks or text
            if msg.get('thinking'):
                merged['thinking'] = (prev.get('thinking', '') + '\n' + msg['thinking']).strip()
            fixed[-1] = merged
        return fixed

    @staticmethod
    def _format_tool_args_brief(tool_name: str, args: dict) -> str:
        """格式化工具参数摘要，保留关键参数让模型能参考上一轮调用
        
        对比 ChatGPT/Cursor：它们保留完整参数，但我们需要控制 token。
        折中方案：只保留最关键的参数，限制总长度。
        """
        if not args:
            return ""
        
        # 不同工具的关键参数（按重要性排序）
        _KEY_PARAMS = {
            'create_node': ['node_type', 'parent_path', 'node_name'],
            'create_wrangle_node': ['wrangle_type', 'node_name', 'run_over'],
            'create_nodes_batch': ['nodes'],
            'connect_nodes': ['from_path', 'to_path', 'input_index'],
            'set_node_parameter': ['node_path', 'param_name', 'value'],
            'get_node_parameters': ['node_path'],
            'get_network_structure': ['network_path'],
            'set_display_flag': ['node_path', 'display', 'render'],
            'execute_python': ['code'],
            'execute_shell': ['command'],
            'search_node_types': ['keyword'],
            'web_search': ['query'],
            'fetch_webpage': ['url'],
            'check_errors': ['node_path'],
            'run_skill': ['skill_name'],
        }
        
        key_params = _KEY_PARAMS.get(tool_name, list(args.keys())[:3])
        parts = []
        for k in key_params:
            if k in args:
                v = args[k]
                v_str = str(v)
                # 代码类参数只取前 60 字符
                if k in ('code', 'vex_code', 'command') and len(v_str) > 60:
                    v_str = v_str[:60] + '...'
                elif len(v_str) > 80:
                    v_str = v_str[:80] + '...'
                parts.append(f'{k}={v_str}')
        
        brief = ', '.join(parts)
        return brief[:200] if len(brief) > 200 else brief  # 总长度限制

    def _strip_fake_tool_results(self, text: str) -> str:
        """检测并移除 AI 伪造的工具调用结果文本。
        
        AI 有时会在回复中伪装成已经调用了工具，输出类似：
          [ok] web_search: 搜索 xxx
          [ok] fetch_webpage: 网页正文 xxx
        这些不是真正的工具调用，需要清除。
        """
        if not text:
            return text
        
        # 检测 [工具执行结果] 头部（这是系统自动生成的格式，AI 不应输出）
        if text.lstrip().startswith('[工具执行结果]') or text.lstrip().startswith('[Tool Result]'):
            # 整段就是伪造的工具摘要，移除头部和 [ok]/[err] 行
            lines = text.split('\n')
            real_lines = []
            for line in lines:
                stripped = line.strip()
                if stripped in ('[工具执行结果]', '[Tool Result]'):
                    continue
                if self._FAKE_TOOL_PATTERNS.match(stripped):
                    continue
                real_lines.append(line)
            text = '\n'.join(real_lines).strip()
        
        # 检测散布在正文中的伪造行
        lines = text.split('\n')
        cleaned = []
        for line in lines:
            if self._FAKE_TOOL_PATTERNS.match(line.strip()):
                continue
            cleaned.append(line)
        
        return '\n'.join(cleaned).strip()

    def _manage_context(self):
        """管理上下文长度 — Cursor 风格轮次裁剪
        
        核心原则（与 _progressive_trim 一致）：
        - **永不截断 user / assistant 消息**
        - 只压缩 tool 结果（role='tool' 的 content）
        - 按「轮次」（以 user 消息为分界）裁剪，保护最近 N 轮
        - 如果仅压缩 tool 仍不够，整轮删除最早的轮次
        - 保持 assistant(tool_calls) ↔ tool 的原生链不被打破
        """
        # ★ 使用 agent 锚定的 history（避免压缩错误 session）
        history = self._agent_history if self._agent_history is not None else self._conversation_history
        if len(history) < 6:
            return  # 太少，不需管理
        
        current_tokens = self.token_optimizer.calculate_message_tokens(history)
        run_session = getattr(self, '_run_session', None)
        params = getattr(self, '_last_agent_params', {}) if run_session else {}
        context_limit = params.get('context_limit') or self._get_current_context_limit()
        
        # 更新预算
        self.token_optimizer.budget.max_tokens = context_limit
        should_compress, reason = self.token_optimizer.should_compress(current_tokens, context_limit)
        
        if not (should_compress and self._auto_optimize):
            if reason and ('警告' in reason or 'warning' in reason.lower()):
                self._addStatus.emit(f"Note: {reason}")
            return

        # Native call chains are an audit record. Automatic trimming for these
        # sessions runs on the request copy, including after a cold restore.
        if any(m.get("tool_calls") or m.get("tool_call_id") for m in history):
            return

        self._append_session_diagnostics_records([
            {
                'event_type': 'context_compress',
                'phase': 'start',
                'reason': reason,
                'mode': 'plan' if self._plan_mode else ('agent' if self._agent_mode else 'ask'),
                'current_tokens': int(current_tokens),
                'context_limit': int(context_limit),
            }
        ])
        
        def commit_history(messages, removed_rounds=0):
            if messages == history:
                return
            params = getattr(self, '_last_agent_params', {})
            if self._memory_initialized and params:
                session_id = getattr(self, '_agent_session_id', None) or self._session_id
                affected = [original for index, (original, candidate) in
                            enumerate(zip(original_rounds, rounds))
                            if index < removed_rounds or original != candidate]
                self._maintain_sleep_memory(flatten_context_rounds(affected), session_id,
                                            params.get('model', 'deepseek-flash'),
                                            params.get('provider', 'deepseek'), deep=True)
            history[:] = messages
        
        old_tokens = current_tokens
        
        # --- 按 user 消息划分轮次 ---
        original_rounds = plan_context_rounds(history, protect_recent_rounds=0).rounds
        rounds = [[msg.copy() for msg in group] for group in original_rounds]
        
        if len(rounds) <= 2:
            return  # 只有 1-2 轮，不裁剪
        
        # --- 第一遍：压缩旧轮次的 tool 结果（保留最近 60%）---
        n_rounds = len(rounds)
        pruning_policy = self.token_optimizer.budget.automatic_pruning_policy(
            self._optimization_strategy
        )
        protect_n = max(2, int(n_rounds * pruning_policy.protect_ratio))
        summarize_tool_content = self.client._summarize_tool_content if hasattr(self.client, '_summarize_tool_content') else None
        compress_old_round_tool_results(rounds, protect_n, summarize_fn=summarize_tool_content)
        
        # 重新计算
        compressed = flatten_context_rounds(rounds)
        new_tokens = self.token_optimizer.calculate_message_tokens(compressed)
        
        if new_tokens < context_limit * self.token_optimizer.budget.compression_threshold:
            # 压缩 tool 就够了
            commit_history(compressed)
            saved = old_tokens - new_tokens
            if saved > 0:
                pct = saved / old_tokens * 100 if old_tokens else 0
                self._addStatus.emit(tr('opt.auto_status', saved))
                self._append_session_diagnostics_records([
                    {
                        'event_type': 'context_compress',
                        'phase': 'result',
                        'strategy': 'tool_summary_only',
                        'saved_tokens': int(saved),
                        'saved_percent': round(pct, 2),
                        'old_tokens': int(old_tokens),
                        'new_tokens': int(new_tokens),
                    }
                ])
            return
        
        # --- 第二遍：统一压缩旧完整轮次并保留真实摘要 ---
        target = int(context_limit * pruning_policy.target_ratio)
        protect_rounds = max(2, int(n_rounds * pruning_policy.target_ratio))
        origin = run_session.session_id if run_session else None
        previous_summary = run_session.context_summary if run_session else self._context_summary
        result = self.token_optimizer.compress_context(
            flatten_context_rounds(rounds),
            protect_recent_rounds=protect_rounds,
            strategy=self._optimization_strategy,
            existing_summary=previous_summary,
        )
        while (result.stats['compressed_tokens'] > target and protect_rounds > 2):
            protect_rounds -= 1
            result = self.token_optimizer.compress_context(
                flatten_context_rounds(rounds),
                protect_recent_rounds=protect_rounds,
                strategy=self._optimization_strategy,
                existing_summary=previous_summary,
            )

        commit_history(result.messages, result.stats['removed_rounds'])
        if origin:
            run_session.context_summary = result.summary
            if origin in self._sessions:
                self._sessions[origin]['context_summary'] = result.summary
        if not origin or origin == self._session_id:
            self._context_summary = result.summary
        removed_rounds = result.stats['removed_rounds']
        
        saved = old_tokens - result.stats['compressed_tokens']
        if saved > 0:
            self._addStatus.emit(tr('opt.auto_status', saved))
            # 只在聊天区顶部插一条提示，不全量重渲染（避免 UI 闪烁/重绘）
            self._insert_compression_notice(removed_rounds)
            pct = saved / old_tokens * 100 if old_tokens else 0
            self._append_session_diagnostics_records([
                {
                    'event_type': 'context_compress',
                    'phase': 'result',
                    'strategy': 'round_prune_with_summary',
                    'saved_tokens': int(saved),
                    'saved_percent': round(pct, 2),
                    'old_tokens': int(old_tokens),
                    'new_tokens': int(result.stats['compressed_tokens']),
                    'removed_rounds': int(removed_rounds),
                    'removed_messages': int(result.stats['removed_messages']),
                    'protected_rounds': int(result.stats['protected_rounds']),
                }
            ])
    
    def _insert_compression_notice(self, removed_rounds: int):
        """在聊天区顶部（第0位）插入一条上下文压缩提示，不重建整个对话区。"""
        from ..ui.cursor_chat_widgets import StatusLine
        layout = self._agent_chat_layout if getattr(self, '_agent_session_id', None) else self.chat_layout
        if layout is None:
            return
        text = f"🗜 已自动压缩 {removed_rounds} 轮旧对话以节省 Token"
        notice = StatusLine(text)
        notice.setStyleSheet("background:#1e293b; color:#64748b; font-size:11px; padding:4px 12px; border-radius:4px;")
        # 插到 stretch 之前的第 0 位（最顶部）
        layout.insertWidget(0, notice)

    def _get_context_reminder(self) -> str:
        """生成上下文提醒（极简，强调复用）"""
        parts = []
        
        # 添加当前 Todo 状态（极简）
        todo_summary = self._get_todo_summary_safe()
        if todo_summary:
            # 只保留未完成的 todo
            if "0/" in todo_summary or "pending" in todo_summary.lower():
                parts.append(f"[TODO] {todo_summary.split(':', 1)[-1] if ':' in todo_summary else todo_summary}")
        
        # 提醒复用上下文（极简）
        history = self._agent_history if getattr(self, '_agent_session_id', None) else self._conversation_history
        if len(history) > 2:
            parts.append(f"[{len(history)} messages in context, reuse prior info]")
        
        return " | ".join(parts) if parts else ""

    def _auto_rag_retrieve(self, user_text: str,
                           scene_context: dict = None,
                           conversation_len: int = 0) -> str:
        """自动 RAG: 从用户消息 + Houdini 场景上下文检索文档并注入

        在后台线程调用，不涉及 Qt 控件。
        
        Args:
            user_text: 用户最新消息文本
            scene_context: 主线程收集的场景上下文 (network_path, selected_types, selected_names)
            conversation_len: 当前对话历史条数（用于动态调整注入量）
        """
        try:
            from ..utils.doc_rag import get_doc_index
            index = get_doc_index()
            
            # ★ 动态调整 RAG 注入量：对话越长越精简，避免浪费 token
            if conversation_len > 20:
                max_chars = 400   # 长对话：精简注入
            elif conversation_len > 10:
                max_chars = 800   # 中等对话
            else:
                max_chars = 1200  # 短对话：充分注入
            
            # ★ 场景上下文增强：把选中节点类型也加入检索查询
            enriched_query = user_text
            if scene_context:
                selected_types = scene_context.get('selected_types', [])
                if selected_types:
                    # 把选中节点的类型名加入查询，让 RAG 检索到相关文档
                    enriched_query += ' ' + ' '.join(selected_types)
            
            return index.auto_retrieve(enriched_query, max_chars=max_chars)
        except Exception:
            return ""

    def _get_todo_summary_safe(self) -> str:
        """线程安全地获取 Todo 摘要（优先使用 agent 锚定的 TodoList）"""
        todo = self._agent_todo_list or self.todo_list
        try:
            return todo.get_todos_summary() if todo else ""
        except Exception:
            return ""

    @QtCore.Slot(result=str)
    def _invoke_get_todo_summary(self) -> str:
        todo = self._agent_todo_list or self.todo_list
        return todo.get_todos_summary() if todo else ""

    # ===== URL 识别 =====
    
    def _extract_urls(self, text: str) -> list:
        """从文本中提取 URL"""
        # URL 正则表达式
        url_pattern = r'https?://[^\s<>"\'`\]\)]+[^\s<>"\'`\]\)\.,;:!?]'
        urls = re.findall(url_pattern, text)
        return urls
    
    def _process_urls_in_text(self, text: str) -> str:
        """处理文本中的 URL，添加提示让 AI 获取网页内容"""
        urls = self._extract_urls(text)
        
        if not urls:
            return text
        
        # 如果包含 URL，添加提示
        url_list = "\n".join(f"  - {url}" for url in urls)
        hint = tr('ai.detected_url', url_list)
        
        return text + hint
