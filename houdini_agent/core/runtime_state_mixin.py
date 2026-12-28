# -*- coding: utf-8 -*-
"""Runtime state and agent lifecycle helpers for AITab."""

import logging
import math
import queue
import re
import threading
import time
from datetime import datetime

from houdini_agent.qt_compat import QtCore, QtWidgets
from houdini_agent.ui.i18n import tr
from .thinking_stream_parser import ThinkingStreamParser
from .session_state import SessionState
from .harness_engine import HarnessRuntimeState
from ..utils.dev_feature_toggles import DEV_FEATURE_TOGGLES, is_toggle_enabled
from ..utils.memory_activation import strip_memory_usage


def run_admission_closed(tab):
    return (getattr(tab, '_agent_session_id', None) is not None
            or getattr(tab, '_iteration_busy', False) is True
            or getattr(tab, '_host_recovery_required', False) is True)


def _history_message(message, calls=None):
    clean = message.copy()
    clean.pop("reasoning_content", None)
    clean.pop("thinking_blocks", None)
    clean.pop("_operation", None)
    if clean.get("role") == "user":
        # Prompts generated inside a run are never new submissions.
        clean["_agent_internal"] = True
    if clean.get("role") == "tool" and calls:
        fact = calls.get(clean.get("tool_call_id"))
        if fact:
            clean["_operation"] = fact
    if clean.get("role") == "assistant" and isinstance(clean.get("content"), str):
        clean["content"] = strip_memory_usage(clean["content"]).strip()
    return clean


def _operation_facts(calls):
    """Keep typed outcomes locally. Tool text is not a reliable receipt."""
    from .turn_constraints import write_receipt_status
    from ..utils.tool_registry import get_tool_registry
    facts = {}
    for call in calls:
        key, result = call.get("tool_call_id"), call.get("result")
        if not isinstance(key, str) or not key or not isinstance(result, dict):
            continue
        if not getattr(get_tool_registry().get_meta(call.get("tool_name")), "mutating", False):
            continue
        status = write_receipt_status(result)
        check = result.get("verification")
        if status == "executed" and isinstance(check, dict) and check.get("status") == "verified":
            status = "verified"
        fact = {"tool": call.get("tool_name"), "status": status}
        receipt = result.get("operation_receipt")
        ref = result.get("request_ref") or result.get("operation_id")
        if isinstance(receipt, dict):
            ref = receipt.get("request_ref") or receipt.get("operation_id") or ref
        if isinstance(ref, str) and re.fullmatch(r"[0-9a-f]{32}", ref):
            fact["request_ref"] = ref
        facts[key] = None if key in facts else fact
    return facts


class RuntimeStateMixin:
    @staticmethod
    def _should_reflect_on_result(result: dict) -> bool:
        if not result.get('ok', True):
            return False
        if result.get('tool_calls_history'):
            return True
        final_content = result.get('final_content', '') or result.get('content', '')
        return isinstance(final_content, str) and bool(final_content.strip())

    _TAB_RUNNING_PREFIX = "\u25cf "

    @staticmethod
    def _selection_watch_enabled() -> bool:
        toggle = next(t for t in DEV_FEATURE_TOGGLES if t.env_name == "HOUDINI_AGENT_SELECTION_WATCH")
        return is_toggle_enabled(toggle)

    def _set_running(self, running: bool):
        self._is_running = running
        if hasattr(self, 'chk_confirm_mode'):
            self.chk_confirm_mode.setEnabled(not running)
        if hasattr(self, "effort_combo"):
            self._display_run_effort(None)

        if running:
            self._discard_run_output = False
            self._agent_session_id = self._session_id
            self._run_progress = None
            state = getattr(self, '_sessions', {}).get(self._session_id, {})
            from .run_recovery import pending_write
            if not pending_write(state):
                state.pop('recovery', None)
            state.pop('dismissed_recovery', None)
            self._agent_created_paths = getattr(self, '_session_agent_created_paths', None)
            self._agent_node_map = getattr(self, '_session_node_map', None)
            self._harness_state = HarnessRuntimeState(session_id=self._session_id)
            self._pending_terminal_events = queue.Queue()
            self._agent_response = self._current_response
            self._agent_scroll_area = self.scroll_area
            anchor = getattr(self, '_ctx_anchor', None)
            self._run_session = SessionState.from_legacy_dict(self._session_id, {
                'conversation_history': self._conversation_history,
                'context_summary': getattr(self, '_context_summary', ''),
                'context_anchor': dict(anchor) if isinstance(anchor, dict) else None,
                'token_stats': self._token_stats,
                'created_at': getattr(self, '_session_created_at', None),
            })
            self._agent_history = self._run_session.conversation_history
            self._agent_token_stats = self._token_stats
            self._agent_todo_list = self.todo_list
            self._agent_chat_layout = self.chat_layout

            self._thinking_buffer = ""
            self._content_buffer = ""
            self._current_output_tokens = 0
            self._thinking_stream_parser = ThinkingStreamParser()
            self._fake_warned = False
            self._output_buffer = ""
            self._last_flush_time = time.time()
            self._adaptive_buf_size = 80
            self._adaptive_interval = 0.15
            self._last_render_duration = 0.0
            self._flush_count = 0
            self._is_first_content_chunk = True

            self.client.reset_stop()
            self._thinking_timer = QtCore.QTimer(self)
            # 信号-信号直连：Qt 在对象销毁时自动断开，避免 lambda 捕获已销毁的 self
            self._thinking_timer.timeout.connect(self._updateThinkingTime)
            self._thinking_timer.start(1000)
            self._start_input_glow()
            self._selection_stop_triggered = False
            self._start_selection_watch()
        else:
            self._stop_selection_watch()
            if self._thinking_timer:
                self._thinking_timer.stop()
                self._thinking_timer = None
            self._stop_input_glow()
            self._stop_active_aurora()
            try:
                self.thinking_bar.stop()
            except (RuntimeError, AttributeError):
                pass

            if not self._discard_run_output and self._agent_session_id in self._sessions:
                session_state = self._sessions[self._agent_session_id]
                session_state['current_response'] = self._agent_response
                if self._agent_history is not None:
                    session_state['conversation_history'] = self._agent_history
                if self._agent_token_stats is not None:
                    session_state['token_stats'] = self._agent_token_stats
                if self._agent_todo_list is not None:
                    session_state['todo_list'] = self._agent_todo_list

            self._agent_session_id = None
            self._agent_created_paths = self._agent_node_map = None
            self._agent_response = None
            self._agent_scroll_area = None
            self._agent_history = None
            self._run_session = None
            self._agent_token_stats = None
            self._agent_todo_list = None
            self._agent_chat_layout = None
            self._discard_run_output = False

        self._update_run_buttons()

    def _start_selection_watch(self):
        """★ 启动用户选择监视：Agent 运行期间轮询 Houdini 选择集。

        目的：Agent 运行时若用户在视口/网络里点选节点（手动交互），会与
        主线程正在进行的 hou 操作/cook 交错重入，触发 Qt/hou 段错误崩溃
        （crash 分析 2026-07）。检测到用户改变选择即自动停止 Agent。

        用 hou.ui.addEventLoopCallback 在主线程事件循环轮询，回调天然线程
        安全；request_stop 只 set 线程事件、不触碰 hou 场景，不引入新竞态。
        以启动时的选择为基线，只有之后发生变化才判定为用户操作。
        """
        self._selection_watch_cb = None
        self._agent_selection_baseline = None
        if not self._selection_watch_enabled():
            return
        # 启动瞬间给一个短抑制期，吸收 Agent 首个工具执行前的选择抖动
        self._selection_settle_until = time.time() + 1.0
        try:
            import hou  # type: ignore
            self._agent_selection_baseline = {n.path() for n in hou.selectedNodes()}
            hou.ui.addEventLoopCallback(self._on_selection_poll)
            self._selection_watch_cb = self._on_selection_poll
        except Exception:
            # 无 UI 环境 / hou 不可用 / 无 addEventLoopCallback：静默跳过，不影响运行
            self._selection_watch_cb = None

    def _refresh_selection_baseline(self):
        """★ 把当前选择集刷新为新基线（Agent 每次工具执行后调用）。

        Agent 自身操作（如 create_node、delete_node）会改变节点选择，若不
        更新基线，下一次 poll 会把 Agent 造成的选择变化误判为用户手动操作
        而误触发停止。工具在主线程执行完毕后调用此方法吸收该变化。

        同时记录时间戳建立"抑制窗口"：工具执行可能触发嵌套事件循环
        （cook/UI 刷新），使 poll 在基线刷新前插入、读到 Agent 改后的选择
        而误报。抑制窗口内 poll 只刷新基线、不触发停止，消除该时序竞态。
        仅在监视处于激活状态时更新，避免无谓开销。
        """
        if getattr(self, '_selection_watch_cb', None) is None:
            return
        self._selection_settle_until = time.time() + 2.0
        try:
            import hou  # type: ignore
            self._agent_selection_baseline = {n.path() for n in hou.selectedNodes()}
        except Exception:
            pass  # 读取失败时保留旧基线，不影响运行

    def _stop_selection_watch(self):
        """注销选择监视回调（Agent 结束/停止/AITab 销毁时调用）。"""
        cb = getattr(self, '_selection_watch_cb', None)
        if cb is not None:
            try:
                import hou  # type: ignore
                hou.ui.removeEventLoopCallback(cb)
            except Exception:
                pass
            self._selection_watch_cb = None
        self._agent_selection_baseline = None

    def _on_selection_poll(self):
        """事件循环回调（主线程）：检测到用户改变选择则自动停止 Agent。"""
        if not getattr(self, '_is_running', False):
            return
        if getattr(self, '_selection_stop_triggered', False):
            return
        try:
            import hou  # type: ignore
            current = {n.path() for n in hou.selectedNodes()}
        except Exception:
            return  # 读取失败时保守不触发，避免误停
        # ★ 抑制窗口：工具执行前后（含其触发的 cook/UI 刷新导致的选择抖动）
        #   期间，把当前选择持续吸收为基线、不触发停止，消除 Agent 自身操作
        #   与 poll 之间的时序竞态误报。
        if time.time() < getattr(self, '_selection_settle_until', 0.0):
            self._agent_selection_baseline = current
            return
        baseline = getattr(self, '_agent_selection_baseline', None)
        if baseline is None or current == baseline:
            return
        # 用户改变了选择 → 停止一次（原因提示在 _on_agent_stopped 里写入正文，
        # 避免这里 emit 的状态被后续停止流程覆盖或一闪而过）
        self._selection_stop_triggered = True
        try:
            self.client.request_stop()
        except (RuntimeError, AttributeError):
            pass

    def cleanup(self):
        """销毁前清理：停止所有定时器并请求停止 agent，避免悬空回调。

        当 AITab 被销毁（如切换用户）时，若 agent 仍在运行，运行中的
        QTimer 会在 C++ 对象销毁后继续触发，导致 RuntimeError。
        """
        self._ai_tab_active = False
        self._discard_run_output = True
        self._is_running = False
        try:
            self.client.request_stop()
        except (RuntimeError, AttributeError):
            pass
        executor = getattr(self, '_houdini_main_thread_executor', None)
        if executor is not None:
            # shutdown 本身也会置 blocked。只在此前宿主状态明确时恢复。
            blocked = executor.is_blocked()
            executor.shutdown()
            if not blocked and getattr(self, '_pre_agent_update_mode', None) is not None:
                if self._restore_update_mode() is False:
                    logging.getLogger(__name__).warning('Unable to restore update mode on panel close')
        bar = getattr(self, 'node_context_bar', None)
        if bar is not None:
            bar.shutdown()
        timer = getattr(self, '_auto_save_timer', None)
        if timer is not None:
            timer.stop()
        self._stop_selection_watch()
        for attr in ("_thinking_timer", "_glow_timer"):
            timer = getattr(self, attr, None)
            if timer is not None:
                try:
                    timer.stop()
                except RuntimeError:
                    pass
                setattr(self, attr, None)

    def _start_input_glow(self):
        """启动输入框边框呼吸光晕（AI 运行期间）"""
        self._glow_phase = 0.0
        if not hasattr(self, '_glow_timer') or self._glow_timer is None:
            self._glow_timer = QtCore.QTimer(self)
            self._glow_timer.setInterval(50)
            self._glow_timer.timeout.connect(self._update_input_glow)
        self._glow_timer.start()

    def _stop_input_glow(self):
        """停止输入框呼吸光晕，恢复默认边框"""
        if hasattr(self, '_glow_timer') and self._glow_timer is not None:
            self._glow_timer.stop()
        try:
            self.input_edit.setStyleSheet("")
        except RuntimeError:
            pass

    def _update_input_glow(self):
        """定时器回调：正弦波驱动边框亮度在银灰/亮白之间柔和呼吸"""
        self._glow_phase += 0.04
        t = (math.sin(self._glow_phase) + 1.0) / 2.0
        r = int(100 + (200 - 100) * t)
        g = int(116 + (210 - 116) * t)
        b = int(139 + (220 - 139) * t)
        a = int(60 + 70 * t)
        try:
            self.input_edit.setStyleSheet(
                f"QPlainTextEdit#chatInput {{ border: 1.5px solid rgba({r},{g},{b},{a}); }}"
            )
        except RuntimeError:
            pass

    def _start_active_aurora(self):
        """启动当前活跃 AIResponse 的流光边框"""
        try:
            response = self._agent_response or self._current_response
            if response and hasattr(response, 'aurora_bar'):
                response.start_aurora()
        except RuntimeError:
            pass

    def _stop_active_aurora(self):
        """停止当前活跃 AIResponse 的流光边框"""
        try:
            response = self._agent_response or self._current_response
            if response and hasattr(response, 'aurora_bar'):
                response.stop_aurora()
        except RuntimeError:
            pass

    def _update_run_buttons(self):
        """根据当前显示的 session 是否正在运行，更新 send/stop 按钮和 tab 指示器"""
        current_is_running = (
            self._agent_session_id is not None
            and self._agent_session_id == self._session_id
            and not getattr(self, '_discard_run_output', False)
        )
        any_running = run_admission_closed(self)
        self.btn_stop.setVisible(current_is_running)
        self.btn_send.setVisible(not current_is_running)
        self.btn_send.setEnabled(not any_running)
        if hasattr(self, '_iteration_panel'):
            self._iteration_panel.refresh()
        if hasattr(self, 'node_context_bar'):
            self.node_context_bar.refresh()

        for i in range(self.session_tabs.count()):
            sid = self.session_tabs.tabData(i)
            label = self.session_tabs.tabText(i)
            is_agent_tab = sid == self._agent_session_id and self._agent_session_id is not None
            has_prefix = label.startswith(self._TAB_RUNNING_PREFIX)
            if is_agent_tab and not has_prefix:
                self.session_tabs.setTabText(i, self._TAB_RUNNING_PREFIX + label)
            elif not is_agent_tab and has_prefix:
                self.session_tabs.setTabText(i, label[len(self._TAB_RUNNING_PREFIX):])

    def _restore_update_mode(self):
        """Restore the user's mode; retain the snapshot on failure."""
        user_mode = getattr(self, '_pre_agent_update_mode', None)
        if user_mode is None:
            return
        try:
            import hou  # type: ignore
            if hou.updateModeSetting() != user_mode:
                from .houdini_main_thread_executor import set_guard_mode
                set_guard_mode(hou, user_mode)
                if hou.updateModeSetting() != user_mode:
                    return False
        except Exception as e:
            print(f"[Cook Guard] 恢复 update mode 失败: {e}")
            return False
        self._pre_agent_update_mode = None
        return True

    def _finish_run_output(self):
        self._main_thread_busy = False
        executor = getattr(self, '_houdini_main_thread_executor', None)
        try:
            recovery_failed = (executor is not None and executor.is_blocked() is True) or self._restore_update_mode() is False
        except Exception:
            logging.getLogger(__name__).exception('Unable to verify host recovery')
            recovery_failed = True
        if recovery_failed:
            self._host_recovery_required = True
            QtWidgets.QMessageBox.warning(self, 'Houdini Agent',
                '无法确认 Houdini 操作已结束或更新模式已恢复。发送已禁用。请检查场景和 Update Mode 后重新打开面板。')
        try:
            self.thinking_bar.stop()
        except (RuntimeError, AttributeError):
            pass
        if getattr(self, '_discard_run_output', False):
            self._output_buffer = ''
            self._pending_memory_reinforcement = None
            self._set_running(False)
            self._hideToolStatus.emit()
            if self._pending_user_switch:
                target_user = self._pending_user_switch
                self._pending_user_switch = None
                self._perform_user_switch(target_user)
            return False
        self._finish_thinking_stream()
        if getattr(self, '_output_buffer', ''):
            self._on_append_content(self._output_buffer)
            self._output_buffer = ''
        return True

    @QtCore.Slot()
    def _on_agent_finished(self):
        if getattr(self, '_ai_tab_active', True) is False:
            return
        try:
            run_id, outcome, payload = self._pending_terminal_events.get_nowait()
        except queue.Empty:
            return
        if self._agent_session_id is None or run_id != self._harness_state.run_id:
            return
        try:
            if outcome == 'completed':
                self._on_agent_done(payload)
            elif outcome == 'stopped':
                self._on_agent_stopped(payload)
            else:
                self._on_agent_error(payload)
        except Exception:
            logging.getLogger(__name__).exception('Unable to finalize run %s (%s)', run_id, outcome)
        finally:
            if self._agent_session_id is not None and self._harness_state.run_id == run_id:
                self._set_running(False)

    def _finish_task_acceptance(self, result):
        pending = result.pop('_pending_acceptance', None)
        if pending is None:
            return
        from .task_evidence import format_report
        evidence, confirmed = pending
        evidence.check_scene()
        session_id = self._agent_session_id or self._session_id
        if getattr(self, '_host_recovery_required', False):
            evidence.invalidate()
            evidence.uncertain = True
        report = evidence.report()
        if confirmed is not None:
            try:
                report = self._get_plan_manager().record_acceptance(session_id, confirmed, evidence)
                self._updatePlanStep.emit(session_id, confirmed['plan_id'], '', '', '')
            except Exception:
                logging.getLogger(__name__).exception('Could not save final technical checks')
                report = evidence.report(complete=False)
        result['task_acceptance'] = report
        result['acceptance_note'] = format_report(report)
        self._on_append_content('\n\n' + result['acceptance_note'])

    def _on_agent_done(self, result):
        if not isinstance(result, dict):
            result = {}
        if not self._finish_run_output():
            return
        if '_pending_acceptance' in result:
            self._finish_task_acceptance(result)
        if result.get('fx_delivery'):
            self._on_append_content('\n\n' + result['fx_delivery'])
            result['acceptance_note'] = (result.get('acceptance_note', '') + '\n\n' + result['fx_delivery']).strip()
        self._fire_session_hook('on_session_end', self._agent_session_id or self._session_id)

        response = self._agent_response or self._current_response
        history = self._agent_history if self._agent_history is not None else self._conversation_history
        stats = self._agent_token_stats or self._token_stats

        try:
            if response:
                response.finalize()
        except RuntimeError:
            response = None

        tool_calls_history = result.get('tool_calls_history', [])
        new_messages = result.get('new_messages', [])
        # The compacted view belongs to the provider, never the session archive.
        if result.get('compacted'):
            target_sid = self._agent_session_id or self._session_id
            if target_sid == self._session_id:
                self._ctx_anchor = None
                self._ctx_ratio = 1.0
            if target_sid in getattr(self, '_sessions', {}):
                self._sessions[target_sid]['context_anchor'] = None
        if new_messages:
            facts = _operation_facts(tool_calls_history)
            for message in new_messages:
                if message is new_messages[-1] and message.get('role') == 'assistant' and not message.get('tool_calls'):
                    continue
                history.append(_history_message(message, facts))

        final_content = result.get('final_content', '')
        if not final_content or not final_content.strip():
            for message in reversed(new_messages):
                if message.get('role') == 'assistant' and message.get('content'):
                    content = message['content']
                    stripped = re.sub(r'<think>[\s\S]*?</think>', '', content).strip()
                    if stripped:
                        final_content = content
                        break
            if not final_content or not final_content.strip():
                final_content = result.get('content', '')

        thinking_text = ""
        clean_content = ""
        if final_content:
            thinking_parts = re.findall(r'<think>([\s\S]*?)</think>', final_content)
            thinking_text = '\n'.join(thinking_parts).strip() if thinking_parts else ''
            clean_content = re.sub(r'<think>[\s\S]*?</think>', '', final_content).strip()
            clean_content = strip_memory_usage(clean_content).strip()
            clean_content = self._strip_fake_tool_results(clean_content)

        if result.get('acceptance_note'):
            clean_content = (clean_content + '\n\n' + result['acceptance_note']).strip()

        need_final = bool(clean_content) or bool(new_messages) or not history or history[-1].get('role') != 'assistant'
        if need_final:
            final_msg = {'role': 'assistant', 'content': clean_content or tr('ai.no_content')}
            if thinking_text:
                final_msg['thinking'] = thinking_text
            py_shells = []
            sys_shells = []
            for tool_call in tool_calls_history:
                tool_name = tool_call.get('tool_name', '')
                tool_args = tool_call.get('arguments', {})
                tool_result = tool_call.get('result', {})
                if tool_name == 'execute_python' and tool_args.get('code'):
                    py_shells.append({
                        'code': tool_args['code'],
                        'output': tool_result.get('result', ''),
                        'error': tool_result.get('error', ''),
                        'success': bool(tool_result.get('success')),
                    })
                elif tool_name == 'execute_shell' and tool_args.get('command'):
                    sys_shells.append({
                        'command': tool_args['command'],
                        'output': tool_result.get('result', ''),
                        'error': tool_result.get('error', ''),
                        'success': bool(tool_result.get('success')),
                        'cwd': tool_args.get('cwd', ''),
                    })
            if py_shells:
                final_msg['python_shells'] = py_shells
            if sys_shells:
                final_msg['system_shells'] = sys_shells
            history.append(final_msg)

        light_messages = []
        params = getattr(self, '_last_agent_params', {})
        session_id = self._agent_session_id or self._session_id
        if self._memory_initialized and params and clean_content and result.get('ok', True):
            from ..utils.reflection import LIGHT_SLEEP_INTERVAL
            session = self._sessions.get(session_id)
            if session is not None:
                completed = self._collect_recent_rounds(history, 1)
                if completed and completed[0].get('role') == 'user':
                    pending = session.setdefault('pending_light_rounds', [])
                    pending.append(completed)
                    if len(pending) >= LIGHT_SLEEP_INTERVAL:
                        light_messages = [msg for group in pending for msg in group]
                        pending.clear()

        self._manage_context()
        if light_messages:
            self._maintain_sleep_memory(light_messages, session_id,
                                        params.get('model', 'deepseek-flash'),
                                        params.get('provider', 'deepseek'), deep=False)

        usage = result.get('usage', {})
        new_call_records = result.get('call_records', [])
        if usage:
            stats['input_tokens'] += usage.get('prompt_tokens', 0)
            stats['output_tokens'] += usage.get('completion_tokens', 0)
            stats['reasoning_tokens'] = stats.get('reasoning_tokens', 0) + usage.get('reasoning_tokens', 0)
            stats['cache_read'] += usage.get('cache_hit_tokens', 0)
            stats['cache_write'] = stats.get('cache_write', 0) + usage.get('cache_write_tokens', 0)
            stats['cache_miss'] = stats.get('cache_miss', 0) + usage.get('cache_miss_tokens', 0)
            stats['total_tokens'] += usage.get('total_tokens', 0)
            stats['requests'] += 1

            from houdini_agent.utils.token_optimizer import calculate_cost
            model_name = self.model_combo.currentText()
            this_cost = calculate_cost(
                model=model_name,
                input_tokens=usage.get('prompt_tokens', 0),
                output_tokens=usage.get('completion_tokens', 0),
                cache_hit=usage.get('cache_hit_tokens', 0),
                cache_miss=usage.get('cache_miss_tokens', 0),
                reasoning_tokens=usage.get('reasoning_tokens', 0),
                cache_write=usage.get('cache_write_tokens', 0),
            )
            stats['estimated_cost'] = stats.get('estimated_cost', 0.0) + this_cost

        if new_call_records:
            if not hasattr(self, '_call_records'):
                self._call_records = []
            self._call_records.extend(new_call_records)
            # ★ 更新真实 API 上下文 token 锚点（最近一次请求的 input + (output - reasoning)）
            last_valid_rec = None
            for rec in reversed(new_call_records):
                if isinstance(rec, dict) and int(rec.get('input_tokens') or 0) > 0:
                    last_valid_rec = rec
                    break
            if last_valid_rec is not None and not result.get("compacted"):
                rec_in = int(last_valid_rec.get('input_tokens') or 0)
                rec_out = int(last_valid_rec.get('output_tokens') or 0)
                rec_reason = int(last_valid_rec.get('reasoning_tokens') or 0)
                actual_ctx = max(0, rec_in + max(0, rec_out - rec_reason))
                anchor = {
                    'tokens': actual_ctx,
                    'hist_len': len(history),
                }
                try:
                    if hasattr(self, '_calculate_heuristic_context_tokens') and (
                        not self._agent_session_id or self._agent_session_id == self._session_id
                    ):
                        h_est = self._calculate_heuristic_context_tokens()
                        if h_est > 0:
                            ratio = round(min(2.0, max(0.2, float(actual_ctx) / float(h_est))), 3)
                            anchor['ratio'] = ratio
                            self._ctx_ratio = ratio
                except Exception:
                    pass
                target_sid = self._agent_session_id or self._session_id
                if target_sid in getattr(self, '_sessions', {}):
                    self._sessions[target_sid]['context_anchor'] = anchor
                if not self._agent_session_id or self._agent_session_id == self._session_id:
                    self._ctx_anchor = anchor
            call_rows = []
            for record in new_call_records:
                if not isinstance(record, dict):
                    continue
                call_rows.append({
                    'event_type': 'api_call_record',
                    'model': record.get('model'),
                    'iteration': record.get('iteration'),
                    'latency': record.get('latency'),
                    'input_tokens': record.get('input_tokens'),
                    'output_tokens': record.get('output_tokens'),
                    'reasoning_tokens': record.get('reasoning_tokens'),
                    'cache_hit': record.get('cache_hit'),
                    'cache_miss': record.get('cache_miss'),
                    'total_tokens': record.get('total_tokens'),
                    'estimated_cost': record.get('estimated_cost'),
                    'has_tool_calls': bool(record.get('has_tool_calls')),
                })
            self._append_session_diagnostics_records(
                call_rows,
                session_id=self._agent_session_id or self._session_id,
            )

        if usage:
            if not self._agent_session_id or self._agent_session_id == self._session_id:
                self._update_token_stats_display()

            cache_hit = usage.get('cache_hit_tokens', 0)
            cache_write = usage.get('cache_write_tokens', 0)
            cache_miss = usage.get('cache_miss_tokens', 0)
            prompt_toks = usage.get('prompt_tokens', 0) or (cache_hit + cache_write + cache_miss)
            cache_rate = usage.get('cache_hit_rate', 0)
            harness_trace = usage.get('harness_trace', [])

            if cache_hit > 0 and prompt_toks > 0:
                rate_percent = cache_rate * 100
                self._addStatus.emit(f"Cache: {cache_hit}/{prompt_toks} ({rate_percent:.0f}%)")

            if harness_trace:
                if not hasattr(self, '_harness_trace_records'):
                    self._harness_trace_records = []
                now_ts = datetime.now().strftime('%H:%M:%S')
                model_name = self.model_combo.currentText()
                persisted_rows = []
                for record in harness_trace:
                    item = dict(record or {})
                    item.setdefault('time', now_ts)
                    item.setdefault('model', model_name)
                    self._harness_trace_records.append(item)
                    persisted_rows.append(item)
                if len(self._harness_trace_records) > 2000:
                    self._harness_trace_records = self._harness_trace_records[-2000:]

                self._append_harness_trace_records(
                    persisted_rows,
                    session_id=self._agent_session_id or self._session_id,
                )
                session_rows = []
                for item in persisted_rows:
                    compress_stats = {
                        'compressed_messages': item.get('compressed_messages'),
                        'removed_messages': item.get('removed_messages'),
                        'compression_ratio': item.get('compression_ratio'),
                    }
                    compress_stats = {key: value for key, value in compress_stats.items() if value is not None}
                    session_rows.append({
                        'event_type': 'harness_round',
                        'source': 'ai_client',
                        'iteration': item.get('iteration'),
                        'tool_count': item.get('tool_count'),
                        'dedup_hits': item.get('dedup_hits'),
                        'early_skips': item.get('early_skips'),
                        'failed_tools': item.get('failed_tools'),
                        'retry_count': item.get('retries'),
                        'compress_stats': compress_stats or None,
                    })
                self._append_session_diagnostics_records(
                    session_rows,
                    session_id=self._agent_session_id or self._session_id,
                )

                total_tools = sum(int(item.get('tool_count', 0) or 0) for item in harness_trace)
                dedup_hits = sum(int(item.get('dedup_hits', 0) or 0) for item in harness_trace)
                early_skips = sum(int(item.get('early_skips', 0) or 0) for item in harness_trace)
                failed_tools = sum(int(item.get('failed_tools', 0) or 0) for item in harness_trace)
                self._addStatus.emit(
                    f"Harness: tools={total_tools}, dedup={dedup_hits}, skip={early_skips}, failed={failed_tools}"
                )

        if self._memory_initialized and self._should_reflect_on_result(result):
            reflect_params = dict(getattr(self, '_last_agent_params', {}))
            reflect_result = dict(result)
            reflect_result['final_content'] = final_content
            reflect_result['_memory_recall'] = getattr(self, '_pending_memory_reinforcement', None) or {}
            reflect_result['_memory_session_id'] = self._agent_session_id or self._session_id
            reflect_result['_feedback_token'] = getattr(self._agent_response or self._current_response, '_feedback_token', '')
            self._pending_memory_reinforcement = None
            def do_reflect():
                self._reflect_after_task(reflect_result, reflect_params)
            reflect_thread = threading.Thread(target=do_reflect, daemon=True)
            reflect_thread.start()
        elif getattr(self, '_pending_memory_reinforcement', None):
            self._record_unknown_memory_recall()

        # A completed run must not be checkpointed as an interruption at final autosave.
        self._run_progress = None
        agent_sid = self._agent_session_id
        if self._auto_save_cache and len(history) > 0 and agent_sid:
            if agent_sid in self._sessions:
                self._sessions[agent_sid]['conversation_history'] = history
                self._sessions[agent_sid]['token_stats'] = stats
            self._save_session_workspace()

        self._set_running(False)
        self._hideToolStatus.emit()
        self._update_context_stats()
        self._maybe_generate_title(agent_sid, history)
        if getattr(getattr(self, '_harness_state', None), 'yolo_plan_id', ''):
            self._continue_yolo_plan(agent_sid, result)

    def _on_agent_error(self, error):
        RuntimeStateMixin._finish_interruption(self, error, stopped=False)

    def _on_agent_stopped(self, payload=None):
        RuntimeStateMixin._finish_interruption(self, payload, stopped=True)

    def _finish_interruption(self, error, *, stopped):
        if not self._finish_run_output():
            return
        selection_stop = stopped and getattr(self, '_selection_stop_triggered', False)
        warning = ("⚠ 检测到你手动操作了 Houdini（选择了节点）。"
                   "为防止与 Agent 操作冲突导致崩溃，已自动停止本次任务。") if selection_stop else ""
        marker = "[因用户手动操作 Houdini 自动停止]" if selection_stop else "[Stopped by user]"
        if isinstance(error, dict):
            # Keep only actual call/result messages, never a retry prompt,
            # an image injected as user text or an uncommitted final answer.
            history = self._agent_history if self._agent_history is not None else self._conversation_history
            facts = _operation_facts(error.get("tool_calls_history", []))
            history.extend(_history_message(m, facts) for m in error.get("new_messages", [])
                           if m.get("role") == "tool" or (m.get("role") == "assistant" and m.get("tool_calls")))
            status = error.get("write_status")
            progress = getattr(self, "_run_progress", None)
            if progress is not None and status in ("executed", "unknown", "not_started"):
                progress.write_status = status
            if status in ("executed", "unknown"):
                state = self._sessions.get(self._agent_session_id, {})
                state.pop("retry_turn", None)
                state["writes_paused"] = True
            error = error.get("error", "")
        if error:
            warning = (warning + "\n" + error).strip()
            marker = (marker if stopped else "[Error]") + " " + error
        if getattr(self, '_pending_memory_reinforcement', None):
            self._record_unknown_memory_recall()

        response = self._agent_response or self._current_response
        try:
            if response:
                response.finalize()
                response.add_status("Stopped" if stopped else tr('status.error'))
                if warning and hasattr(response, "show_warning"):
                    response.show_warning(warning)
        except RuntimeError:
            pass

        self._ensure_history_ends_with_assistant(marker)
        from .run_recovery import remember
        remember(self)
        if getattr(self, '_auto_save_cache', False) is True:
            self._save_session_workspace(quiet=True)
        self._set_running(False)
        self._hideToolStatus.emit()

        if stopped and getattr(self, "_pending_user_switch", None):
            target_user = self._pending_user_switch
            self._pending_user_switch = None
            self._perform_user_switch(target_user)

    def _ensure_history_ends_with_assistant(self, fallback_content: str):
        """确保 conversation_history 以 assistant 消息结尾。"""
        history = self._agent_history if self._agent_history is not None else self._conversation_history
        if history and history[-1].get('role') in ('user', 'tool'):
            history.append({'role': 'assistant', 'content': fallback_content})
