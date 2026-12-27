# -*- coding: utf-8 -*-
"""Tool execution policy, dispatch, main-thread Houdini execution, cook guards, and snapshot helpers for AITab."""

import json
import queue
import re
import time
import traceback

from houdini_agent.qt_compat import QtCore, on_ui_thread
from houdini_agent.ui.i18n import tr
from houdini_agent.core.harness_engine import GovernedToolExecutor
from houdini_agent.core.houdini_main_thread_executor import OPERATION_ID_KEY


class ToolExecutionMixin:
    def _registry_execution_mode(self) -> str:
        params = getattr(self, '_last_agent_params', {})
        execution_context = params.get('execution_context') or {}
        if getattr(self, '_agent_session_id', None) and execution_context.get('type') == 'confirmed_plan':
            return "plan_executing"
        if getattr(self, '_agent_session_id', None) and isinstance(params, dict) and 'plan_mode' in params:
            return 'plan_planning' if params['plan_mode'] else ('agent' if params['use_agent'] else 'ask')
        if self._plan_mode:
            return "plan_executing" if self._plan_phase == "executing" else "plan_planning"
        return "agent" if self._agent_mode else "ask"

    def _authorize_registry_dispatch(self, tool_name: str, runtime: str = None) -> dict:
        if tool_name == "scene_info":
            return {"allowed": True}
        try:
            from ..utils.tool_registry import get_tool_registry, resolve_tool_runtime
            registry = get_tool_registry()
            if runtime is None:
                runtime = resolve_tool_runtime(registry, tool_name)
            return registry.authorize_dispatch(
                tool_name, self._registry_execution_mode(), runtime
            )
        except Exception as exc:
            return {"allowed": False, "error": f"Tool Registry unavailable: {exc}"}

    def _capture_pre_agent_update_mode(self):
        """记录本轮 Agent 启动前的 Houdini update mode。

        该快照用于区分用户/hip 原始 Manual 和 Cook Guard 临时 Manual。
        已有快照时保留原值，避免恢复失败或 Plan 执行阶段覆盖真实原始模式。
        """
        if getattr(self, '_pre_agent_update_mode', None) is not None:
            return self._pre_agent_update_mode
        self._agent_explicit_update_mode = None
        executor = getattr(self, '_houdini_main_thread_executor', None)
        if executor is not None and hasattr(executor, 'set_explicit_update_mode'):
            executor.set_explicit_update_mode(None)
        try:
            import hou  # type: ignore
            self._pre_agent_update_mode = hou.updateModeSetting()
        except Exception:
            self._pre_agent_update_mode = None
        return self._pre_agent_update_mode

    def _build_manual_mode_directive(self, confirm_mode: bool = True) -> str:
        """★ 若用户/hip 自身处于 Manual 更新模式，返回一段 system prompt 硬约束。

        判断依据是 _pre_agent_update_mode（在 _on_send 时记录的用户原始模式），
        而非当前 hou.updateModeSetting()：后者在 Agent 运行期间会被 Cook Guard
        临时切为 Manual，直接读会误把「Agent 临时保护」当成「用户持久设置」。
        只有当用户原始模式就是 Manual 时才注入，避免噪声。
        """
        try:
            import hou  # type: ignore
        except Exception:
            return ""
        user_mode = getattr(self, '_pre_agent_update_mode', None)
        try:
            if user_mode is None:
                return ""
            if user_mode != hou.updateMode.Manual:
                return ""
        except Exception:
            return ""
        mode_rule = (
            "本轮未经用户确认，不得持久切换为 Auto。"
            if confirm_mode else
            "本轮可直接执行 core guidance 规定的目标范围临时验证。"
        )
        return (
            "[Houdini 状态 — 重要] 当前 hip 文件的更新模式是 **Manual（手动）**，这是用户的持久设置。\n"
            "当前视口、下游几何和空几何读数可能尚未刷新；在 freshness 未确认前，不能把空几何单独当作拓扑或参数错误证据。\n"
            + mode_rule
        )

    def _cook_displayed_nodes_if_manual(self):
        """★ 在 Manual 保护模式下，对当前工作区的 display 节点做针对性 cook
        
        v1.4.4 修复：Agent 运行期间处于 Manual 模式时，修改工具不触发 cook，
        导致读取工具（get_network_structure、check_errors 等）返回 stale 数据，
        AI 误以为操作未生效。
        
        策略：只 cook 当前 /obj 下各 geo 容器中设置了 Display Flag 的节点。
        这是最小范围的 cook，只刷新 AI 关注的节点数据而不触发全场景 cook。
        """
        if getattr(self, '_pre_agent_update_mode', None) is None:
            return  # 不在 Agent cook 保护模式下，无需处理
        try:
            import hou  # type: ignore
            if hou.updateModeSetting() != hou.updateMode.Manual:
                return  # 当前不是 Manual 模式，无需处理
            
            # 收集所有需要 cook 的 display 节点
            cooked = 0
            for child in hou.node('/obj').children():
                # 只处理 geo 类型容器（SOP 网络）
                if child.type().name() not in ('geo', 'subnet'):
                    continue
                try:
                    display_node = child.displayNode()
                    if display_node is not None:
                        # ★ 跳过含体积/VDB 的 display 节点：force cook 会驱动 GPU
                        #   体积重绘，与用户视口交互叠加时易引发主线程渲染竞态崩溃
                        #   （GR_VolumeVK，见 crash 分析 2026-07）。
                        from ..utils.fx_dependencies import cache_read_block
                        if cache_read_block(display_node) or self._display_node_has_volume(display_node):
                            continue
                        display_node.cook(force=True)
                        cooked += 1
                except Exception:
                    pass  # 单个节点 cook 失败不影响其他
            if cooked:
                print(f"[Cook Guard] Manual 模式下针对性 cook 了 {cooked} 个 display 节点")
        except Exception as e:
            print(f"[Cook Guard] 针对性 cook 失败: {e}")

    @staticmethod
    def _display_node_has_volume(display_node) -> bool:
        """判断 display 节点几何是否含 Volume/VDB primitive（用于跳过强制 cook）。

        含体积/VDB 时返回 True，让调用方跳过 cook(force=True)，避免驱动
        GPU 体积重绘与用户视口交互竞态。判断失败时保守返回 False（不跳过）。
        """
        try:
            import hou  # type: ignore
            # 节点尚未 cook 过时不强制读取几何（geometry() 可能触发 cook），
            # 直接跳过以避免竞态：未 cook 的体积节点更危险。
            if display_node.needsToCook():
                return True
            geo = display_node.geometry()
            if geo is None:
                return False
            for ptype in (hou.primType.Volume, hou.primType.VDB):
                if geo.countPrimType(ptype) > 0:
                    return True
            return False
        except Exception:
            return False

    def _on_update_todo(self, todo_id: str, text: str, status: str):
        """更新 Todo 列表（跟随对话流内联显示）
        
        使用 agent 锚定的 todo_list / chat_layout，防止切换会话后
        写入错误的窗口。
        """
        if getattr(self, '_discard_run_output', False) is True:
            return
        try:
            # 优先使用 agent 锚定的目标（会话 A 运行时不受会话 B 影响）
            todo = self._agent_todo_list or self.todo_list
            layout = self._agent_chat_layout or self.chat_layout
            if not todo:
                return
            # 确保 todo_list 已在对应 chat_layout 中
            self._ensure_todo_in_chat(todo, layout)
        except RuntimeError:
            return  # widget 已被 clear 销毁
        if text:
            todo.add_todo(todo_id, text, status)
        else:
            todo.update_todo(todo_id, status)

    @staticmethod
    def _geometry_validation_signal_from_result(result: dict) -> dict:
        signal = result.get('validation_signal') if isinstance(result, dict) else None
        if isinstance(signal, dict):
            return {
                'manual_mode': bool(signal.get('manual_mode_detected')),
                'is_empty_geometry': bool(signal.get('display_geometry_empty')),
                'recommended_next_action': signal.get('recommended_next_action'),
            }
        if isinstance(result, dict):
            return {
                'manual_mode': bool(result.get('manual_mode')),
                'is_empty_geometry': bool(result.get('is_empty_geometry')),
                'recommended_next_action': result.get('recommended_next_action'),
            }
        return {'manual_mode': False, 'is_empty_geometry': False, 'recommended_next_action': None}

    def _apply_geometry_validation_loop_guard(self, tool_name: str, args: dict, result: dict, mode: str) -> dict:
        if not isinstance(result, dict) or not result.get('success'):
            return result
        state = getattr(self, '_geometry_validation_loop_state', None)
        if not isinstance(state, dict):
            state = {}
            self._geometry_validation_loop_state = state

        target = args.get('node_path') or args.get('parent_path') or ''
        if tool_name == 'cook_node' and target:
            entry = state.setdefault(target, {'empty_count': 0, 'cook_after_empty': False})
            if entry.get('empty_count', 0) > 0:
                entry['cook_after_empty'] = True
            return result

        if tool_name not in {'get_geometry_summary', 'verify_network'}:
            return result

        signal = self._geometry_validation_signal_from_result(result)
        if not (signal.get('manual_mode') and signal.get('is_empty_geometry')):
            if target:
                state.pop(target, None)
            return result

        entry = state.setdefault(target, {'empty_count': 0, 'cook_after_empty': False})
        entry['empty_count'] = int(entry.get('empty_count', 0) or 0) + 1
        if entry['empty_count'] >= 2 and entry.get('cook_after_empty'):
            result['validation_blocked'] = True
            result['validation_block_reason'] = 'manual_empty_geometry_after_cook'
            result['validation_confidence'] = 'blocked'
            result['recommended_next_action'] = 'temporary_auto_validate'
            hint = (
                'geometry_empty_after_cook: Manual update mode still reports empty geometry. '
                'Follow recommended_next_action=temporary_auto_validate in Direct Execute mode; '
                'do not keep using ordinary cook_node, parameter schema checks, or Sphere/Box replacement as validation.'
            )
            result['recovery_hint'] = hint
            self._append_session_diagnostics_records([
                {
                    'event_type': 'geometry_validation_loop_guard',
                    'tool': tool_name,
                    'target': target,
                    'mode': mode,
                    'manual_mode': True,
                    'is_empty_geometry': True,
                    'recommended_next_action': signal.get('recommended_next_action'),
                }
            ])
        return result

    def _after_tool_result(self, tool_name: str, result: dict, arguments=None) -> None:
        self._track_agent_created_paths(tool_name, result, arguments)
        if tool_name != 'set_update_mode' or not on_ui_thread(self):
            return
        self._record_update_mode(result)

    def _record_update_mode(self, result):
        if not isinstance(result, dict) or not result.get('success') or not result.get('persistent_update_mode_change'):
            return
        data = result.get('data')
        mode_kind = data.get('mode_kind') if isinstance(data, dict) else None
        if mode_kind not in {'auto', 'manual'}:
            mode_kind = result.get('mode_kind')
        self._agent_explicit_update_mode = mode_kind if mode_kind in {'auto', 'manual'} else None
        executor = getattr(self, '_houdini_main_thread_executor', None)
        if executor is not None and hasattr(executor, 'set_explicit_update_mode'):
            executor.set_explicit_update_mode(self._agent_explicit_update_mode)
        try:
            import hou  # type: ignore
            self._pre_agent_update_mode = hou.updateModeSetting()
        except Exception:
            self._pre_agent_update_mode = None

    def _execute_tool_with_policy(self, tool_name: str, kwargs: dict) -> dict:
        """Execute one tool through the shared governed execution owner."""
        mode = self._registry_execution_mode()
        state = self._harness_state
        session_id = (state.session_id if state else None) or self._agent_session_id or self._session_id
        from .turn_constraints import pending_paused, proposal_conflict
        paused = (pending_paused(self, plan=mode == "plan_executing")
                  or getattr(state, "writes_paused", False) is True
                  or getattr(state, "plan_approval_pending", False) is True)
        def cancelled():
            return state is not None and (state is not self._harness_state
                                          or getattr(state, "writes_paused", False) is True
                                          or self.client.is_stop_requested() is True)

        context = {
            'dispatch_cancelled': cancelled,
            'history_attempted': getattr(state, 'history_attempted', False) is True,
            'explicit_writes': getattr(state, 'explicit_writes', None),
            'mode': mode,
            'session_id': session_id,
            'run_id': state.run_id if state else '',
            'iteration': state.iteration if state else 0,
            'username': str(getattr(self, '_username', '') or ''),
            'plan_phase': self._plan_phase,
            'confirm_mode': bool(getattr(self, '_confirm_mode', False)),
            'yolo_mode': bool(state and self._agent_session_id and state.session_id == self._agent_session_id
                              and getattr(state, 'yolo_mode', False) is True),
            'user_message': str(getattr(self, '_current_user_message', '') or ''),
            'inherited_limits': frozenset({"*"}) if paused else getattr(state, 'inherited_limits', frozenset()),
            'remember_memory_calls': int(getattr(self, '_remember_memory_calls', 0) or 0),
            'agent_created_paths': frozenset(
                self._active_created_paths() or set()
            ),
        }
        if tool_name == "cook_node" and not context["confirm_mode"]:
            def cook_preflight(path):
                # The scan reads node metadata only. Never call HOM on this worker.
                report = self._execute_tool_in_main_thread(
                    "inspect_frame_range_risk", {"node_path": path, "frames": [1]})
                data = report.get("data") or {}
                return report.get("success") and data.get("scan_complete") and data.get("risk_level") == "low"
            context["cook_preflight"] = cook_preflight
        retry_counts = state.policy_retry_counts if state else {}

        def execute(name, args, confirmed):
            iterations = getattr(getattr(self, "_tool_exposure", None), "fx_iterations", None)
            from .fx_iteration import Iterations
            if isinstance(iterations, Iterations) and iterations.exhausted(name, args):
                return {"success": False, "error": "Three measured edits did not improve this parameter. Stop tuning it and revise the approach."}
            trials = getattr(state, "visual_trials", None)
            def dispatch(payload):
                attempted = context["explicit_writes"]
                bind_box = name in ("create_node", "create_nodes_batch") and "box" not in (attempted or {})
                mismatch = proposal_conflict(name, payload, context, consume=True)
                if mismatch:
                    return {"success": False, "error_code": "policy_denied",
                            "execution_stage": "not_started", "error": mismatch}
                # A lost receipt is not evidence that no change happened.
                # Consume retry eligibility after permission and before dispatch.
                session = getattr(self, "_sessions", {}).get(session_id)
                if session and session.get("retry_turn"):
                    from .turn_constraints import conflicts
                    from ..utils.tool_registry import get_tool_registry
                    if name == "create_plan" or conflicts(name, payload, get_tool_registry().get_meta(name), {"*"}):
                        session.pop("retry_turn", None)
                if name == "undo_redo" and state is not None:
                    # This tool is a serialized execution barrier. Even an
                    # uncertain result must not advance the stack a second time.
                    state.history_attempted = True
                outcome = self._execute_tool_impl(name, payload, skip_builtin_confirm=confirmed or context["yolo_mode"])
                if bind_box and attempted and "box" in attempted and isinstance(outcome, dict) and outcome.get("success"):
                    check = outcome.get("verification") or {}
                    paths = check.get("created_paths") or [check.get("node_path")]
                    known = check.get("node_type") == "box" if name == "create_node" else len(payload["nodes"]) == 1
                    if known and check.get("status") == "verified" and len(paths) == 1:
                        attempted["box"] = paths[0]
                return outcome
            if name in ("preview_fx_motion", "preview_fx_versions"):
                exposure = getattr(self, "_tool_exposure", None)
                if not exposure or name not in exposure.exposed_names():
                    return {"success": False, "error": "FX preview requires image permission"}
            if trials is not None:
                from ..utils.tool_registry import _MUTATING_TOOLS, is_fx_observation
                exposure = getattr(self, "_tool_exposure", None)
                allowed = bool(exposure and "visual_trial" in exposure.exposed_names())
                mutating = name in _MUTATING_TOOLS and not is_fx_observation(name, args)
                result = trials.dispatch(name, args, dispatch, allowed=allowed, mutating=mutating)
            elif name == "visual_trial" or "visual_choice" in args:
                result = {"success": False, "error": "Visual trial requires an active run"}
            else:
                result = dispatch(args)
            result = self._apply_geometry_validation_loop_guard(name, args, result, mode)
            self._after_tool_result(name, result, args)
            return result

        def audit(record):
            return self._append_session_diagnostics_records([record], session_id=session_id, strict=True)

        def trace(event, **fields):
            if state:
                state.add_trace(event, **fields)
            if event == 'tool_policy':
                self._append_policy_timeline(tool_name, fields.get('action', ''), fields.get('reason', ''),
                                             context=context)

        owner = GovernedToolExecutor(
            self._tool_policy_engine,
            execute,
            confirm=self._request_tool_confirmation,
            audit=audit,
            trace=trace,
            retry_counts=retry_counts,
            partial_batches=getattr(state, 'partial_batches', None),
            retry_limit=self._policy_retry_limit,
            execution_failures=state.execution_failures if state else None,
            audit_state=state.audit_state if state else self.__dict__.setdefault('_tool_audit_state', {}),
        )
        result = owner.execute(tool_name, kwargs, context)
        if isinstance(result, dict) and tool_name != "read_tool_result":
            try:
                from .tool_result_store import ToolResultStore
                result = ToolResultStore(self._cache_dir, session_id).archive_if_large(tool_name, result)
            except Exception:
                try:
                    self._append_session_diagnostics_records([{
                        "event_type": "tool_result_archival",
                        "tool": tool_name,
                        "success": False,
                        "error_code": "archive_failed",
                    }], session_id=session_id)
                except Exception:
                    pass
        if tool_name == "remember_memory":
            self._remember_memory_calls = int(getattr(self, "_remember_memory_calls", 0) or 0) + 1
        if not result.get('success'):
            self._addStatus.emit(f"恢复建议: {tool_name} 被拒绝或执行失败，可打开 Policy 时间线排查")
        return result

    def _execute_tool_with_todo(self, tool_name: str, **kwargs) -> dict:
        """执行工具，包含 Todo 相关的工具
        
        注意：此方法在后台线程调用，Houdini 操作必须通过信号调度到主线程执行。
        不依赖 hou 模块的工具（execute_shell 等）直接在后台线程执行，避免阻塞 UI。
        """
        kwargs.pop('_harness_policy_checked', None)
        kwargs.pop('_harness_skip_confirm', None)
        return self._execute_tool_with_policy(tool_name, kwargs)

    def _skill_risk_level(self, skill_name: str) -> str:
        """返回 skill 的 risk_level（'low'/'normal'/'high'），未知/查询失败按最保守 'normal' 处理。

        用 name->risk_level 映射缓存到实例属性，避免每次调用都遍历 skill 列表。
        risk_level 语义：'low'=只读/不改场景（规划阶段可用）；其余=会改场景/建图（规划阶段拦）。
        """
        if not skill_name:
            return 'normal'
        cache = getattr(self, '_skill_risk_cache', None)
        if cache is None:
            cache = {}
            try:
                from ..skills import list_skills
                for info in list_skills():
                    cache[info.get('name', '')] = info.get('risk_level', 'normal')
            except Exception:
                pass
            self._skill_risk_cache = cache
        return cache.get(skill_name, 'normal')

    def _execute_tool_impl(self, tool_name: str, kwargs: dict, skip_builtin_confirm: bool = False) -> dict:
        """Execute a tool after the public harness/policy boundary has run."""
        kwargs = dict(kwargs or {})
        mode = self._registry_execution_mode()

        authorization = self._authorize_registry_dispatch(tool_name)
        if not authorization.get("allowed"):
            return {"success": False, "error": authorization.get("error", "Tool dispatch denied")}
        meta = authorization.get("meta")
        if meta is None:
            return {"success": False, "error": f"Tool metadata unavailable: {tool_name}"}

        # ★ Stop 检测：用户请求停止时立即返回，不再排队新工具
        if self.client.is_stop_requested():
            return {"success": False, "error": "用户已请求停止"}
        
        # ★ 主线程执行器保护：timeout/shutdown 后由 executor fail closed，
        #   避免新的 Houdini 工具信号与迟到主线程操作重叠。
        executor = getattr(self, '_houdini_main_thread_executor', None)
        if executor is not None and executor.is_blocked():
            if meta.runtime != "local":
                return {
                    "success": False,
                    "error": "Houdini 主线程执行器处于阻塞状态，为避免崩溃已拒绝新的 Houdini 工具执行。请重启面板后再继续。"
                }
        
        # ★ Ask 模式安全守卫：拦截任何不在白名单的工具
        if mode == 'ask':
            try:
                from ..utils.tool_registry import get_tool_registry
                _ask_allowed = get_tool_registry().is_tool_allowed_in_mode(tool_name, "ask")
            except Exception:
                _ask_allowed = False
            if not _ask_allowed:
                return {
                    "success": False,
                    "error": tr('ask.restricted', tool_name)
                }
        
        # ★ Plan 规划阶段安全守卫
        if ToolExecutionMixin._registry_execution_mode(self) == 'plan_planning':
            # run_skill 在规划阶段仅允许只读 skill（risk_level == 'low'）：
            # 只读 skill（get_node_card / analyze_* / inspect_*）可分析现网、查真实参数以设计计划；
            # 会改场景/建图的 skill（setup_*，risk_level != low）留到执行阶段。
            if tool_name == 'run_skill':
                skill_name = (kwargs or {}).get('skill_name', '')
                if self._skill_risk_level(skill_name) != 'low':
                    return {
                        "success": False,
                        "error": (f"Plan 规划阶段不允许执行会改场景/建图的 skill '{skill_name}'，"
                                  f"仅可运行只读 skill（如 get_node_card、analyze_*、inspect_*）辅助设计计划")
                    }
            else:
                try:
                    from ..utils.tool_registry import get_tool_registry
                    _plan_allowed = get_tool_registry().is_tool_allowed_in_mode(
                        tool_name, "plan_planning"
                    )
                except Exception:
                    _plan_allowed = False
                if not _plan_allowed:
                    return {
                        "success": False,
                        "error": f"Plan 规划阶段不允许执行 {tool_name}，只能使用查询工具和 create_plan"
                    }

        
        # ★ 确认模式：对关键节点操作弹出预览确认
        if (not skip_builtin_confirm) and self._confirm_mode and meta.requires_confirmation:
            confirmed = self._request_tool_confirmation(tool_name, kwargs)
            if not confirmed:
                return {
                    "success": False,
                    "error": tr('ask.user_cancel', tool_name)
                }
        
        # ★ 显示工具执行状态
        self._showToolStatus.emit(tool_name)
        
        try:
            if tool_name == "run_isolated_probe":
                from ..utils.isolated_probe import run_probe
                return run_probe(kwargs, self.client.is_stop_requested)
            if tool_name == "web_search":
                return self.client._execute_web_search(kwargs)
            if tool_name == "fetch_webpage":
                return self.client._execute_fetch_webpage(kwargs)

            # ★ Plan 模式专用工具处理
            if tool_name == "create_plan":
                return self._handle_create_plan(kwargs)
            
            elif tool_name == "update_plan_step":
                return self._handle_update_plan_step(kwargs)
            
            elif tool_name == "ask_question":
                return self._handle_ask_question(kwargs)
            
            # 处理 Todo 相关工具（纯 Python 操作，线程安全）
            if tool_name == "add_todo":
                todo_id = kwargs.get("todo_id", "")
                text = kwargs.get("text", "")
                status = kwargs.get("status", "pending")
                self._updateTodo.emit(todo_id, text, status)
                return {"success": True, "result": f"Added todo: {text}"}
            
            elif tool_name == "update_todo":
                todo_id = kwargs.get("todo_id", "")
                status = kwargs.get("status", "done")
                self._updateTodo.emit(todo_id, "", status)
                return {"success": True, "result": f"Updated todo {todo_id} to {status}"}

            elif tool_name == "get_operation_status":
                request_ref = str(kwargs.get("request_ref") or kwargs.get("operation_id") or "").strip()
                if not request_ref:
                    return {"success": False, "error": "request_ref is required"}
                session_id = self._agent_session_id or self._session_id or ''
                receipt = executor.get_operation_status(request_ref, session_id=session_id) if executor else None
                if receipt is None and session_id:
                    receipt = next((
                        item for item in self._read_operation_receipts(session_id)
                        if item.get("session_id") == session_id
                        and request_ref in (item.get("request_ref"), item.get("operation_id"))
                    ), None)
                state = str((receipt or {}).get("state") or "unknown")
                return {
                    "success": receipt is not None,
                    "result": receipt,
                    "request_ref": request_ref,
                    "replay_safe": state == "not_started",
                    "recovery_status": state,
                    "error": "Operation receipt not found" if receipt is None else "",
                }

            elif tool_name == "list_operation_receipts":
                try:
                    limit = max(1, min(int(kwargs.get("limit", 20)), 100))
                except (TypeError, ValueError):
                    return {"success": False, "error": "limit must be an integer from 1 to 100"}
                session_id = self._agent_session_id or self._session_id or ''
                receipts = executor.list_operation_receipts(limit=limit, session_id=session_id) if executor else []
                if not receipts and session_id:
                    receipts = [r for r in self._read_operation_receipts(session_id)
                                if r.get("session_id") == session_id][-limit:]
                return {"success": True, "result": receipts}

            elif tool_name == "inspect_tool_contract":
                name = str(kwargs.get("name") or "").strip()
                if not name:
                    return {"success": False, "error": "name is required"}
                from ..utils.tool_registry import get_tool_registry
                contract = get_tool_registry().inspect_contract(name)
                return {
                    "success": contract is not None,
                    "result": contract,
                    "error": "Tool contract not found" if contract is None else "",
                }

            elif tool_name == "search_tool_contracts":
                try:
                    limit = max(1, min(int(kwargs.get("limit", 20)), 100))
                except (TypeError, ValueError):
                    return {"success": False, "error": "limit must be an integer from 1 to 100"}
                tags = kwargs.get("tags") or []
                if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
                    return {"success": False, "error": "tags must be an array of strings"}
                if type(kwargs.get("load", False)) is not bool:
                    return {"success": False, "error": "load must be a boolean"}
                if kwargs.get("load"):
                    exposure = getattr(self, '_tool_exposure', None)
                    if exposure is None or exposure.mode != mode:
                        return {"success": False, "error": "No active tool exposure for this execution mode"}
                    return exposure.load(
                        query=str(kwargs.get("query") or ""), tags=tags,
                        mode=str(kwargs.get("mode") or ""), limit=limit,
                    )
                from ..utils.tool_registry import get_tool_registry
                contracts = get_tool_registry().search_contracts(
                    query=str(kwargs.get("query") or ""),
                    mode=str(kwargs.get("mode") or ""),
                    tags=set(tags),
                    limit=limit,
                )
                return {"success": True, "result": contracts}

            elif tool_name == "read_tool_result":
                result_ref = str(kwargs.get("result_ref") or "").strip()
                if not result_ref:
                    return {"success": False, "error": "result_ref is required"}
                try:
                    offset = int(kwargs.get("offset", 0))
                    limit = int(kwargs.get("limit", 6000))
                    from .tool_result_store import ToolResultStore
                    session_id = self._agent_session_id or self._session_id
                    result = ToolResultStore(self._cache_dir, session_id).read(
                        result_ref=result_ref,
                        pointer=str(kwargs.get("pointer") or ""),
                        offset=offset,
                        limit=limit,
                    )
                    return result
                except (FileNotFoundError, KeyError, IndexError, ValueError, TypeError) as exc:
                    return {"success": False, "error": f"Unable to read tool result: {exc}"}
            
            # 不依赖 hou 的工具 → 直接在后台线程执行（避免阻塞 UI）
            if meta.runtime == "local":
                return self._execute_tool_in_bg(tool_name, kwargs)

            # docs 类 skill 不碰 hou：后台执行，避免占用 Houdini 主线程
            if tool_name == "run_skill":
                from ..skills import is_hou_free_skill
                if is_hou_free_skill((kwargs or {}).get("skill_name", "")):
                    return self._execute_tool_in_bg(tool_name, kwargs)

            if tool_name == "capture_network":
                # Houdini 只在主线程空闲时重绘网络编辑器：先框选，让出主线程，再抓图
                framed = self._execute_tool_in_main_thread(tool_name, kwargs)
                if not framed.get("_capture_pending"):
                    return framed
                time.sleep(0.3)
                return self._execute_tool_in_main_thread(tool_name, dict(kwargs, _stage="grab"))
            
            # 其他工具需要在主线程执行（Houdini hou 模块操作）
            return self._execute_tool_in_main_thread(tool_name, kwargs)
        finally:
            self._hideToolStatus.emit()
    
    def _execute_tool_in_bg(self, tool_name: str, kwargs: dict) -> dict:
        """在后台线程直接执行工具（不阻塞 UI 主线程）
        
        仅用于不依赖 hou 模块的工具，如 execute_shell、search_local_doc 等。
        """
        try:
            mode = self._registry_execution_mode()
            if tool_name == "execute_shell":
                session = getattr(self, "_agent_session_id", None) or getattr(self, "_session_id", None)
                return self.mcp.execute_tool(tool_name, kwargs, mode=mode, shell_session=session)
            return self.mcp.execute_tool(tool_name, kwargs, mode=mode)
        except Exception as e:
            import traceback
            return {"success": False, "error": tr('ai.bg_exec_err', f"{e}\n{traceback.format_exc()[:300]}")}
    
    # 主线程工具执行超时（秒）
    # 修改操作可能触发 Houdini cook，需要足够的超时时间
    _TOOL_MAIN_THREAD_TIMEOUT = 120.0

    def _emit_tool_request(self, tool_name, kwargs):
        self._pending_tool_request_queue.put((tool_name, kwargs))
        # BlockingQueuedConnection must never be emitted to our own thread.
        if on_ui_thread(self):
            self._on_execute_tool_main_thread()
        else:
            self._executeToolRequest.emit()

    def _emit_batch_request(self, batch):
        self._pending_tool_batch_queue.put(batch)
        if on_ui_thread(self):
            self._on_execute_tool_batch_main_thread()
        else:
            self._executeToolBatchRequest.emit()

    def _execute_tool_in_main_thread(self, tool_name: str, kwargs: dict) -> dict:
        """在主线程执行工具（线程安全）
        
        Houdini 主线程 queue、timeout、blocked 和 operation envelope 由
        HoudiniMainThreadExecutor 统一管理；如果 executor 缺失，fail closed。
        """
        executor = getattr(self, '_houdini_main_thread_executor', None)
        if executor is not None:
            result = executor.execute(tool_name, kwargs)
            if executor.is_blocked():
                self._main_thread_busy = True
            return result

        return {"success": False, "error": f"Houdini 主线程执行器不可用，拒绝执行 {tool_name}"}

    def _operation_identity(self) -> dict:
        """The routing anchor captures the scene before the worker starts."""
        import hashlib

        identity = {"executor_id": str(getattr(self, "_executor_id", "unknown"))}
        session_id = str(getattr(self, "_agent_session_id", None) or getattr(self, "_session_id", None) or "unknown")
        owner = (session_id, getattr(getattr(self, "_harness_state", None), "run_id", None))
        if not on_ui_thread(self):
            saved, snapshot = getattr(self, "_operation_snapshot", (None, None))
            if owner == saved:
                return dict(snapshot)
            return dict(identity, houdini_version="unknown", hip_path="", scene_id="unknown")
        try:
            import hou  # type: ignore
            hip_path = str(hou.hipFile.path() or "")
            houdini_version = str(hou.applicationVersionString())
            scene_material = "\0".join((identity["executor_id"], session_id, hip_path))
            identity.update({
                "houdini_version": houdini_version,
                "hip_path": hip_path,
                "scene_id": "scene_" + hashlib.sha256(scene_material.encode("utf-8")).hexdigest()[:24],
            })
        except Exception:
            identity.update({"houdini_version": "unknown", "hip_path": "", "scene_id": "unknown"})
        self._operation_snapshot = (owner, dict(identity))
        return identity

    def _execute_tools_batch_in_main_thread(self, batch: list) -> list:
        """在主线程批量执行只读工具（减少 N 次信号往返为 1 次）

        Args:
            batch: [(tool_name, kwargs), ...]

        Returns:
            [result_dict, ...]（与 batch 顺序一致）
        """
        if getattr(self, '_houdini_main_thread_executor', None) is None:
            return [
                {"success": False, "error": "Houdini 主线程执行器不可用，拒绝执行 batch"}
                for _ in batch
            ]
        from .turn_constraints import preflight_proposals
        blocked = preflight_proposals(batch, getattr(getattr(self, "_tool_exposure", None), "proposal_context", None))
        return [blocked.get(i) or self._execute_tool_with_todo(name, **dict(args or {}))
                for i, (name, args) in enumerate(batch)]

    def _queued_tool_cancelled(self, executor, operation_id, queued):
        if not on_ui_thread(self) or getattr(self, "_ai_tab_active", True) is False or (executor and executor.is_blocked()):
            return True
        if queued and (executor is None or not executor.owns_pending_request(operation_id)):
            return True
        return bool(getattr(self, "_agent_session_id", None) and (
            getattr(self, "_discard_run_output", False) or self.client.is_stop_requested()))

    def _reject_pending_tool(self, operation_id, batch_size=None):
        result = {"success": False, "error": "请求已取消或会话已更换，未执行工具。", "execution_stage": "not_started"}
        if batch_size is not None:
            result = [result.copy() for _ in range(batch_size)]
        if operation_id is not None:
            result = {"operation_id": operation_id, "result": result}
        self._tool_result_queue.put(result)

    @QtCore.Slot()
    def _on_execute_tool_batch_main_thread(self, batch=None):
        """在主线程批量执行只读工具的槽函数

        所有工具在主线程依次执行（它们是快速的只读查询），
        然后将结果列表一次性放入队列返回给调用线程。
        """
        queued = batch is None
        if queued:
            pending_q = getattr(self, '_pending_tool_batch_queue', None)
            if pending_q is not None:
                try:
                    batch = pending_q.get_nowait()
                except Exception:
                    return
            else:
                return
        executor = getattr(self, '_houdini_main_thread_executor', None)
        operation_id = None
        request_batch = []
        for tool_name, kwargs in batch:
            request_kwargs = dict(kwargs or {})
            item_operation_id = request_kwargs.pop(OPERATION_ID_KEY, None)
            if operation_id is None:
                operation_id = item_operation_id
            request_batch.append((tool_name, request_kwargs))

        if self._queued_tool_cancelled(executor, operation_id, queued):
            return self._reject_pending_tool(operation_id, len(batch))

        # ★ 读取前 Cook（v1.4.4）：批量读取也需要确保数据新鲜
        try:
            from ..utils.tool_registry import get_tool_registry
            registry = get_tool_registry()
            needs_cook = any(
                bool((registry.get_execution_semantics(tn) or {}).get("cook_before_read"))
                for tn, _ in request_batch
            )
        except Exception:
            needs_cook = False
        if needs_cook:
            self._cook_displayed_nodes_if_manual()
        
        results = []
        for tool_name, kwargs in request_batch:
            if self._queued_tool_cancelled(executor, operation_id, queued):
                results.append({"success": False, "error": "请求已取消，未执行工具。"})
                continue
            try:
                result = self.mcp.execute_tool(tool_name, kwargs, mode=self._registry_execution_mode())
            except Exception as e:
                result = {"success": False, "error": str(e)}
            from .task_evidence import record_host_result
            record_host_result(self, tool_name, kwargs, result)
            results.append(result)
        if executor is not None and operation_id is not None:
            self._tool_result_queue.put(executor.attach_result(operation_id, results))
        else:
            self._tool_result_queue.put(results)
        # ★ 吸收 Agent 操作造成的选择变化（与单工具执行同理）
        self._refresh_selection_baseline()
    # ------------------------------------------------------------------
    # Plan 模式工具处理
    # ------------------------------------------------------------------
    # 已迁移到 core/plan_mixin.py (PlanMixin)

    # 已自带 checkpoint 追踪的工具（在 _on_add_node_operation 中有专用分支）
    _SELF_TRACKING_TOOLS = frozenset({
        'create_node', 'create_nodes_batch', 'create_wrangle_node',
        'delete_node', 'set_node_parameter',
    })

    @staticmethod
    def _snapshot_network_children() -> dict:
        """快照当前网络的子节点列表 {path: {name, type, path}}"""
        try:
            import hou  # type: ignore
            network = None
            try:
                editor = hou.ui.curDesktop().paneTabOfType(hou.paneTabType.NetworkEditor)
                if editor:
                    network = editor.pwd()
            except Exception:
                pass
            if not network:
                network = hou.node('/obj/geo1') or hou.node('/obj')
            if not network:
                return {}
            return {
                node.path(): {
                    'name': node.name(),
                    'type': node.type().name(),
                    'path': node.path(),
                }
                for node in network.children()
            }
        except Exception:
            return {}

    # ------------------------------------------------------------------
    #  节点路径收集：记录工具涉及的节点，用于后续去歧义
    # ------------------------------------------------------------------

    _NODE_PATH_RE = re.compile(r'/(?:obj|out|shop|stage|tasks|ch|mat|img)/[\w/]+')

    _AGENT_CREATION_TOOLS = frozenset({
        'create_node', 'create_nodes_batch', 'create_wrangle_node',
        'copy_node', 'create_named_null', 'build_fx_branch', 'build_fx_study', 'revise_fx_layer',
    })

    def _active_created_paths(self):
        origin = getattr(self, '_agent_created_paths', None)
        return origin if origin is not None else getattr(self, '_session_agent_created_paths', None)

    def _track_agent_created_paths(self, tool_name: str, result: dict, arguments: dict = None):
        """把本 session agent 创建成功的节点路径记入 _session_agent_created_paths。

        数据来源：创建类工具的 verification.created_paths，或通用 _node_changes.created。
        rename 时迁移旧路径到 verification.new_path。
        """
        created = self._active_created_paths()
        if created is None or not isinstance(result, dict) or not result.get('success'):
            return
        if tool_name == 'delete_node':
            path = (arguments or {}).get('node_path')
            if path:
                created.difference_update({p for p in created if p == path or p.startswith(path + "/")})
            return
        if tool_name == 'rename_node':
            verification = result.get('verification') or {}
            old_path = verification.get('old_path')
            new_path = verification.get('new_path')
            if old_path and new_path:
                moved = {p for p in created if p == old_path or p.startswith(old_path + "/")}
                created.difference_update(moved)
                created.update(new_path + p[len(old_path):] for p in moved)
            return
        if tool_name not in self._AGENT_CREATION_TOOLS:
            return
        verification = result.get('verification') or {}
        for path in verification.get('created_paths') or []:
            if path:
                created.add(path)
        node_changes = result.get('_node_changes') or {}
        for node in node_changes.get('created', []):
            if node.get('path'):
                created.add(node['path'])

    def _collect_node_paths_from_tool(self, result: dict, arguments: dict = None):
        """从工具执行的结果和参数中提取 Houdini 节点路径，累积到 _session_node_map。"""
        import re
        paths: set[str] = set()

        # 从 result 和 arguments 中用正则提取所有形如 /obj/geo1/box1 的路径
        for source in (result, arguments):
            if not source:
                continue
            raw = json.dumps(source, default=str) if isinstance(source, dict) else str(source)
            paths.update(self._NODE_PATH_RE.findall(raw))

        # 从 _node_changes 中提取
        node_changes = result.get('_node_changes') if isinstance(result, dict) else None
        if node_changes:
            for n in node_changes.get('created', []):
                if n.get('path'):
                    paths.add(n['path'])
            for n in node_changes.get('deleted', []):
                if n.get('path'):
                    paths.add(n['path'])

        # 写入 _session_node_map: name → set[path]
        mapping = getattr(self, '_agent_node_map', None)
        if mapping is None:
            mapping = self._session_node_map
        for p in paths:
            name = p.rsplit('/', 1)[-1]
            if name:
                mapping.setdefault(name, set()).add(p)

    def _resolve_bare_node_names(self, text: str) -> str:
        """保留 AI 回复中的相对/短节点引用。

        数据来源：当前会话中 AI 工具调用涉及的节点路径（_session_node_map）。
        旧版本会把裸节点名自动扩写成 /obj/... 完整路径；现在用户可见回复
        优先保留相对路径/短名称，工具参数仍使用完整路径。
        """
        return text

    @staticmethod
    def _diff_network_children(before: dict, after: dict):
        """对比前后子节点快照，返回 {created: [...], deleted: [...]} 或 None"""
        before_paths = set(before.keys())
        after_paths = set(after.keys())
        created = [after[p] for p in sorted(after_paths - before_paths)]
        deleted = [before[p] for p in sorted(before_paths - after_paths)]
        if not created and not deleted:
            return None
        return {'created': created, 'deleted': deleted}

    @QtCore.Slot()
    def _on_execute_tool_main_thread(self, tool_name=None, kwargs=None):
        """在主线程执行工具（槽函数）
        
        注意：此方法在主线程中执行，直接操作 Houdini API 是安全的。
        所有修改操作包裹在 undo group 中，支持一键撤销整个 Agent 操作。
        ★ 对于未自带 checkpoint 的修改工具，会在执行前后快照网络子节点以检测变更。
        
        ★ macOS 线程安全说明：
        Houdini 的 hou 模块不是线程安全的。macOS 上 Cocoa/AppKit 要求 UI 和
        场景操作必须在主线程执行，否则会导致 EXC_BAD_ACCESS。
        此方法通过 BlockingQueuedConnection 信号从后台线程触发，保证在主线程执行。
        
        ★ Cook 保护（v1.4.3）：
        对可能触发 cook 的修改工具，在执行前临时切换为手动更新模式，
        执行完毕后恢复原模式。这样 setDisplayFlag/connect 等操作不会
        立即触发耗时的场景 cook，避免阻塞主线程导致死锁。
        """
        queued = tool_name is None and kwargs is None
        if queued:
            pending_q = getattr(self, '_pending_tool_request_queue', None)
            if pending_q is None:
                return
            try:
                tool_name, kwargs = pending_q.get_nowait()
            except Exception:
                return
        executor = getattr(self, '_houdini_main_thread_executor', None)
        operation_id = (kwargs or {}).get(OPERATION_ID_KEY)
        if self._queued_tool_cancelled(executor, operation_id, queued):
            return self._reject_pending_tool(operation_id)
        if executor is not None:
            kwargs = dict(kwargs or {})
            kwargs.pop(OPERATION_ID_KEY, None)
            execute_tool = lambda name, args: self.mcp.execute_tool(
                name, args, mode=self._registry_execution_mode()
            )
            result = executor.run_in_main_thread(
                tool_name=tool_name,
                kwargs=kwargs,
                execute_tool=execute_tool,
                cook_before_read=self._cook_displayed_nodes_if_manual,
                snapshot_network_children=self._snapshot_network_children,
                diff_network_children=self._diff_network_children,
                refresh_selection_baseline=self._refresh_selection_baseline,
                self_tracking_tools=self._SELF_TRACKING_TOOLS,
                error_formatter=lambda exc: tr('ai.tool_exec_err', str(exc)),
            )
        else:
            try:
                result = self.mcp.execute_tool(
                    tool_name, kwargs, mode=self._registry_execution_mode()
                )
            except Exception as e:
                result = {"success": False, "error": tr('ai.tool_exec_err', str(e))}

        if tool_name == "set_update_mode":
            self._record_update_mode(result)
        elif tool_name == "save_hip" and result.get("success"):
            self._operation_identity()
        from .task_evidence import record_host_result
        record_host_result(self, tool_name, kwargs, result, operation_id if executor is not None else None)
        # ★ 清除主线程忙标记：主线程 slot 已返回。
        self._main_thread_busy = False

        # ★ macOS 崩溃修复：不要在 BlockingQueuedConnection slot 内调用 processEvents()。
        if executor is not None and operation_id is not None:
            self._tool_result_queue.put(executor.attach_result(operation_id, result))
        else:
            self._tool_result_queue.put(result)
