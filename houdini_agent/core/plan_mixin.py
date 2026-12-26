# -*- coding: utf-8 -*-
"""
PlanMixin — Plan 模式工具处理相关方法

从 ai_tab.py 拆分出的 Mixin，包含：
  - _handle_create_plan
  - _handle_update_plan_step
  - _handle_ask_question
  - _on_render_ask_question      (@QtCore.Slot())
  - _show_plan_generation_progress (@QtCore.Slot(dict))
  - _on_create_streaming_plan    (@QtCore.Slot())
  - _on_update_streaming_plan    (@QtCore.Slot(str))
  - _flush_streaming_plan
  - _on_render_plan_viewer
  - _on_update_plan_step         (@QtCore.Slot(str, str, str))
  - _on_plan_confirmed
  - _on_plan_rejected

所需 self 属性/方法（由 AITab.__init__ 或其他 Mixin 提供）：
  _plan_manager, _plan_phase, _session_id,
  _showGenerating, _renderPlanViewer, _updatePlanStep,
  _askQuestionRequest, _showPlanning,
  _ask_question_result_queue, _pending_ask_questions,
  _streaming_plan_card, _streaming_plan_acc, _streaming_plan_timer_active,
  _active_plan_viewer,
  chat_container, chat_layout,
  _scroll_to_bottom, _conversation_history,
  _set_running, _add_ai_response, _agent_response, _current_response,
  _start_active_aurora, _last_agent_params, _run_agent
"""

import queue
import threading
import time
import uuid

from houdini_agent.qt_compat import QtCore, QtWidgets

from ..ui.i18n import tr
from ..utils.plan_manager import StalePlanTarget, PlanQualityError, get_plan_manager, normalize_plan_answers, validate_plan_questions
from ..utils.plan_runtime import PlanRuntime
from .turn_constraints import AUTO_PLAN_INTENTS, RENEWAL_INTENTS, may_draft, pending_paused, restrictions, task_intent
from ..ui.cursor_plan_widgets import AskQuestionCard, PlanViewer, StreamingPlanCard


class PlanMixin:
    """Plan 模式 Mixin：Plan 工具处理、交互卡片渲染与执行流程"""

    def _get_plan_manager(self):
        if self._plan_manager is None:
            user_paths = getattr(self, '_user_paths', None)
            cache_root = getattr(user_paths, 'user_root', None)
            self._plan_manager = get_plan_manager(cache_root)
        return self._plan_manager

    def _restore_plan_projection(self):
        """Derive the UI phase and projection from the current session's Plan file."""
        if (getattr(self, '_streaming_plan_card', None) is not None
            and self._streaming_plan_session != self._session_id):
            self._streaming_plan_card.deleteLater()
            self._streaming_plan_card = None
        manager = self._get_plan_manager()
        plan = manager.load_plan(self._session_id)
        status = plan.get('status', 'draft') if plan else ''
        plan_key = (
            (self._session_id, plan.get('plan_id'))
            if plan and plan.get('plan_id') else None
        )
        phase_by_status = {
            'draft': 'awaiting_confirmation',
            'confirmed': 'executing',
            'executing': 'executing',
            'completed': 'completed',
            'blocked': 'blocked',
        }
        self._plan_phase = phase_by_status.get(status, 'idle')
        state = getattr(self, '_sessions', {}).get(self._session_id, {})
        if status != 'draft' or state.get('renew_plan_id') != plan.get('plan_id'):
            state.pop('renew_plan_id', None)
        if (status == 'draft' and not state.get('renew_plan_id')
                and (state.get('review_plan') != plan_key or manager.requires_renewal(self._session_id, plan))):
            state['plan_blocked'] = True
        else:
            state.pop('plan_blocked', None)
        already_projected = (
            plan_key is not None
            and getattr(self, '_projected_plan_key', None) == plan_key
            and getattr(self, '_active_plan_viewer', None) is not None
        )
        if plan and status != 'rejected' and not already_projected and hasattr(self, '_renderPlanViewer'):
            self._active_plan_viewer = None
            self.__dict__.setdefault('_pending_plan_viewer_queue', queue.Queue()).put(plan)
            self._renderPlanViewer.emit()
        elif not plan or status == 'rejected':
            self._active_plan_viewer = None
            self._projected_plan_key = None
        return plan

    # ------------------------------------------------------------------
    # Plan 模式工具处理
    # ------------------------------------------------------------------

    def _handle_create_plan(self, kwargs: dict) -> dict:
        """处理 create_plan 工具调用（后台线程）"""
        try:
            session_id = self._agent_session_id
            if not session_id:
                return {"success": False, "error": "No active Plan session"}
            run = getattr(self, '_harness_state', None)
            source = getattr(self, '_current_user_message', None)
            if source is None:
                source = getattr(self, '_latest_user_message', lambda: '')()
            intent = task_intent(source)
            limits = restrictions(source, intent=intent) if isinstance(source, str) else frozenset()
            if "create_plan" in limits or getattr(run, 'writes_paused', False) is True:
                return {"success": False, "error": "Plan creation is not authorized for this request."}
            binding = (getattr(self, '_last_agent_params', None) or {}).get('quick_selection')
            options = {'selection_binding': binding} if binding is not None else {}
            if isinstance(source, str) and source and intent not in AUTO_PLAN_INTENTS:
                options["approval"] = "draft_only" if intent in {"draft", "replace_plan"} else "manual"
            manager = self._get_plan_manager()
            session = getattr(self, '_sessions', {}).get(session_id, {})
            if getattr(self, '_run_session', None) is not None and isinstance(getattr(run, "session_id", None), str):
                from .send_orchestrator_mixin import _last_submission
                request = getattr(run, "plan_request", None)
                if (not request or run.session_id != session_id or self._run_session.session_id != session_id
                        or request[0] is None or request[0] is not _last_submission(self._run_session.conversation_history)
                        or not may_draft(intent, request[1])):
                    raise StalePlanTarget()
                options["expected_current"] = request[1]
            elif isinstance(source, str) and source and not may_draft(intent, manager.load_plan(session_id)):
                raise StalePlanTarget()
            plan_data = manager.create_plan(session_id, kwargs, **options)
            if run is not None:
                run.plan_request = None
            if getattr(run, 'writes_paused', False) is True:
                manager.hold_draft(session_id)
            elif "*" not in limits:
                session.pop("plan_blocked", None)
                # The manager can outlive the panel. Only the originating
                # session and turn may review a fresh card without renewal.
                session["review_plan"] = (session_id, plan_data["plan_id"])
            automatic = (intent in AUTO_PLAN_INTENTS and not limits and not plan_data.get("approval")
                         and not pending_paused(self)
                         and getattr(run, 'yolo_mode', False) is True
                         and run.session_id == session_id and not run.writes_paused
                         and self._registry_execution_mode() == 'plan_planning')
            if automatic:
                run.yolo_plan_id = plan_data["plan_id"]
            self._planCreated.emit(session_id)
            return {
                "success": True,
                "plan_id": plan_data["plan_id"],
                "quality": plan_data["quality"],
                "status": "queued_for_execution" if automatic else "awaiting_confirmation",
                "result": "Plan saved. End planning now. YOLO will start execution automatically." if automatic else f"Plan '{plan_data.get('title', '')}' created with {len(plan_data.get('steps', []))} steps. Waiting for user confirmation."
            }
        except StalePlanTarget:
            return {"success": False, "error": "Plan request expired or not authorized. Current plan retained."}
        except PlanQualityError as exc:
            return {"success": False, "error_kind": "plan_quality", "error": str(exc),
                    "diagnostics": exc.diagnostics}
        except Exception as e:
            return {"success": False, "error": f"Failed to create plan: {e}"}

    def _handle_update_plan_step(self, kwargs: dict) -> dict:
        """处理 update_plan_step 工具调用（后台线程）"""
        try:
            session_id = self._agent_session_id
            if not session_id:
                return {"success": False, "error": "No active Plan session"}
            step_id = kwargs.get('step_id', '')
            status = kwargs.get('status')
            if not isinstance(step_id, str) or not step_id.strip() or status not in {"running", "done", "error", "blocked"}:
                raise ValueError("A step_id and explicit valid status are required.")
            result_summary = kwargs.get('result_summary', '')
            if not isinstance(result_summary, str):
                raise ValueError("result_summary must be a string.")
            evidence = self._resolve_plan_evidence(session_id, kwargs["evidence_refs"]) if "evidence_refs" in kwargs else None
            plan = self._get_plan_manager().update_step(
                session_id, step_id, status, result_summary, evidence=evidence
            )
            if not plan:
                return {"success": False, "error": f"No active plan found for session {session_id}"}
            step = next(item for item in plan["steps"] if item["id"] == step_id)
            state = {
                "step_id": step_id, "status": status, "plan_status": plan["status"],
                "task_acceptance": plan.get("task_acceptance", {"status": "unverified"}),
                "verification": step["verification"], "evidence": step.get("evidence", []),
                "ready_step_ids": [item["id"] for item in PlanRuntime().next_ready_steps(plan)],
                "blocked_step_ids": [item["id"] for item in PlanRuntime().blocked_steps(plan)],
            }
            # 通过信号在主线程更新 PlanViewer 步骤状态
            display_summary = result_summary
            if status == "done":
                display_summary = (display_summary + "\n" + tr('ai.plan_acceptance_unverified')).strip()
            self._updatePlanStep.emit(session_id, plan['plan_id'], step_id, status, display_summary)
            # 检查是否全部完成
            all_steps = plan.get('steps', [])
            done_count = sum(1 for s in all_steps if s.get('status') == 'done')
            error_count = sum(1 for s in all_steps if s.get('status') == 'error')
            total = len(all_steps)

            if plan.get('status') == 'completed':
                return {
                    **state,
                    "success": True,
                    "result": f"Step {step_id} updated to '{status}'. All steps done ({done_count}/{total}, {error_count} errors). Final acceptance pending. Check approved targets after the last write."
                }

            # 返回进度信息，让 AI 知道还有多少步骤要做
            ready_steps = PlanRuntime().next_ready_steps(plan)
            next_step_info = ""
            if ready_steps:
                ns = ready_steps[0]
                next_step_info = f" Next: {ns['id']} \"{ns.get('title', ns.get('description', ns['id']))}\""

            return {
                **state,
                "success": True,
                "result": f"Step {step_id} updated to '{status}'. Progress: {done_count}/{total} done.{next_step_info}"
            }
        except Exception as e:
            return {"success": False, "error": f"Failed to update plan step: {e}"}

    def _resolve_plan_evidence(self, session_id: str, references: list) -> list:
        if not isinstance(references, list) or len(references) > 20:
            raise ValueError("evidence_refs must be a list of at most 20 references.")
        evidence = []
        for reference in references:
            if not isinstance(reference, dict) or set(reference) != {"kind", "ref"}:
                raise ValueError("Evidence references require only kind and ref.")
            kind, ref = reference["kind"], reference["ref"]
            if not isinstance(ref, str) or not ref.strip():
                raise ValueError("Evidence ref must be a non-empty string.")
            if kind == "operation_receipt":
                executor = getattr(self, '_houdini_main_thread_executor', None)
                receipt = executor.get_operation_status(ref) if executor is not None else None
                if receipt is None:
                    receipt = next((item for item in self._read_operation_receipts(session_id)
                                    if item.get("request_ref") == ref or item.get("operation_id") == ref), None)
                if (not isinstance(receipt, dict) or receipt.get("session_id") != session_id
                        or ref not in {receipt.get("request_ref"), receipt.get("operation_id")}):
                    raise ValueError("Operation receipt is unavailable in this session.")
                metadata = {key: receipt.get(key) for key in (
                    "tool_name", "state", "success", "thread_still_running", "scene_consistency",
                )}
            elif kind == "result":
                from .tool_result_store import ToolResultStore
                metadata = ToolResultStore(self._cache_dir, session_id).describe(ref)
            else:
                raise ValueError("Unknown evidence reference kind.")
            evidence.append({"kind": kind, "ref": ref, **metadata})
        return evidence

    def _handle_ask_question(self, kwargs: dict) -> dict:
        if getattr(getattr(self, '_harness_state', None), 'yolo_mode', False) is True:
            return {"success": False, "status": "skipped", "answers": {}, "error_kind": "skipped",
                    "error": "YOLO has no interactive answers. Use reversible defaults within scope. "
                             "Do not invent consent or repeat questions. Report missing prerequisites."}
        questions = kwargs.get('questions', [])
        try:
            validate_plan_questions(questions)
        except ValueError as exc:
            return {"success": False, "error_kind": "invalid_questions", "error": str(exc)}

        request_id = uuid.uuid4().hex
        request = {
            "id": request_id,
            "session_id": getattr(self, '_agent_session_id', None) or self._session_id,
            "questions": questions,
            "queue": queue.Queue(),
            "active": threading.Event(),
        }
        request["active"].set()
        self._plan_question_request = request
        self._ask_question_result_queue = request["queue"]
        status = "cancelled"
        try:
            if self.client.is_stop_requested():
                outcome = {"status": "cancelled"}
            else:
                self.__dict__.setdefault('_pending_ask_question_queue', queue.Queue()).put(request)
                self._askQuestionRequest.emit()
                deadline = time.monotonic() + 300.0
                while True:
                    if self.client.is_stop_requested() or self._session_id != request["session_id"]:
                        outcome = {"status": "cancelled"}
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        outcome = {"status": "timed_out"}
                        break
                    try:
                        outcome = request["queue"].get(timeout=min(0.1, remaining))
                        break
                    except queue.Empty:
                        continue
            status = outcome.get("status", "ui_error") if isinstance(outcome, dict) else "ui_error"
            answers = {}
            if status == "answered":
                try:
                    answers = normalize_plan_answers(questions, outcome.get("answers"))
                except ValueError as exc:
                    status = "invalid_answers"
                    return {"success": False, "status": status, "answers": {},
                            "question_request_id": request_id, "error_kind": status, "error": str(exc)}
            if status not in {"answered", "skipped", "timed_out", "cancelled", "ui_error"}:
                status = "ui_error"
            result = {
                "success": status == "answered", "status": status,
                "question_request_id": request_id, "answers": answers,
                "result": "User answered: " + str(answers) if answers else
                          f"Question request {status}; no consent was given. Do not automatically repeat the questions.",
            }
            if status != "answered":
                result.update(error_kind=status, error=result["result"])
            return result
        finally:
            request["active"].clear()
            self._finishAskQuestionRequest.emit(request_id, status)

    @QtCore.Slot()
    def _on_render_ask_question(self, request=None):
        """主线程：在聊天流中插入 AskQuestionCard"""
        if request is None:
            pending_q = getattr(self, '_pending_ask_question_queue', None)
            if pending_q is not None:
                try:
                    request = pending_q.get_nowait()
                except Exception:
                    request = None
            if request is None:
                request = getattr(self, '_plan_question_request', None)
        if not request or not request["active"].is_set():
            return
        result_queue = request["queue"]
        if request["session_id"] != self._session_id:
            result_queue.put({"status": "cancelled"})
            return

        try:
            card = AskQuestionCard(request["questions"], parent=self.chat_container)
        except Exception:
            result_queue.put({"status": "ui_error"})
            return

        def _on_answered(answers: dict):
            if request["active"].is_set():
                result_queue.put({"status": "answered", "answers": answers})

        def _on_cancelled():
            if request["active"].is_set():
                result_queue.put({"status": "skipped"})

        card.answered.connect(_on_answered)
        card.cancelled.connect(_on_cancelled)
        card.destroyed.connect(lambda *_args: result_queue.put({"status": "cancelled"})
                       if request["active"].is_set() else None)
        self.__dict__.setdefault('_plan_question_cards', {})[request["id"]] = card

        # 插入到对话流
        try:
            self.chat_layout.insertWidget(self.chat_layout.count() - 1, card)
        except Exception:
            result_queue.put({"status": "ui_error"})
            return

        card.setVisible(True)
        if not request["active"].is_set():
            self._on_finish_ask_question(request["id"], "cancelled")
        try:
            self._scroll_to_bottom(force=True)
        except Exception:
            pass

    @QtCore.Slot(str, str)
    def _on_finish_ask_question(self, request_id: str, status: str):
        card = getattr(self, '_plan_question_cards', {}).pop(request_id, None)
        if card is not None:
            try:
                card.finish(status)
            except RuntimeError:
                pass

    @QtCore.Slot(dict)
    def _show_plan_generation_progress(self, accumulated: str):
        """从 create_plan 的流式参数中提取进度信息并显示 Planning... 状态"""
        import re as _re
        # 统计已出现的 step id
        step_ids = _re.findall(r'"id"\s*:\s*"(step-\d+)"', accumulated)
        # 尝试提取 title
        title_match = _re.search(r'"title"\s*:\s*"([^"]{1,30})', accumulated)
        title_part = title_match.group(1) if title_match else ""

        # 检查是否已进入 architecture 部分
        has_arch = '"architecture"' in accumulated
        arch_nodes = _re.findall(r'"id"\s*:\s*"(?!step-)([^"]+)"', accumulated)

        if has_arch and arch_nodes:
            progress = f"architecture ({len(arch_nodes)} nodes)"
        elif step_ids:
            progress = f"step {len(step_ids)}"
            if title_part:
                progress = f"「{title_part}」 {progress}"
        elif title_part:
            progress = f"「{title_part}」"
        else:
            progress = ""

        self._showPlanning.emit(progress)

    @QtCore.Slot()
    def _on_create_streaming_plan(self):
        """主线程：创建流式 Plan 预览卡片并插入聊天流"""
        if getattr(self, '_discard_run_output', False) is True:
            return
        try:
            # 如果已有旧的流式卡片则先移除
            if self._streaming_plan_card is not None:
                self._streaming_plan_card.setParent(None)
                self._streaming_plan_card.deleteLater()

            card = StreamingPlanCard(parent=self.chat_container)
            self._streaming_plan_session = self._session_id
            self._streaming_plan_card = card
            self.chat_layout.insertWidget(self.chat_layout.count() - 1, card)
            self._scroll_to_bottom(force=True)
        except Exception as e:
            print(f"[Plan] Create streaming card error: {e}")

    @QtCore.Slot(str)
    def _on_update_streaming_plan(self, accumulated: str):
        """主线程：将流式 JSON 碎片增量渲染到流式 Plan 卡片

        使用简单的节流策略：缓存最新数据，通过 singleShot 延迟处理，
        避免每个 token 都触发正则解析和 UI 更新。
        """
        self._streaming_plan_acc = accumulated
        if not getattr(self, '_streaming_plan_timer_active', False):
            self._streaming_plan_timer_active = True
            QtCore.QTimer.singleShot(150, self._flush_streaming_plan)

    def _flush_streaming_plan(self):
        """实际执行流式 Plan 卡片更新"""
        self._streaming_plan_timer_active = False
        if self._streaming_plan_card is None:
            return
        acc = getattr(self, '_streaming_plan_acc', '')
        if not acc:
            return
        try:
            old_count = self._streaming_plan_card._rendered_step_count
            self._streaming_plan_card.update_from_accumulated(acc)
            new_count = self._streaming_plan_card._rendered_step_count
            if new_count > old_count:
                self._scroll_to_bottom()
        except Exception as e:
            print(f"[Plan] Update streaming card error: {e}")

    @QtCore.Slot()
    def _on_render_plan_viewer(self, plan_data=None):
        """主线程：将流式 Plan 卡片原地升级为完整交互卡片。

        如果流式卡片已存在 → finalize_with_data 原地补充完整数据。
        如果不存在（边缘情况）→ 创建新卡片。
        """
        if plan_data is None:
            pending_q = getattr(self, '_pending_plan_viewer_queue', None)
            if pending_q is None:
                return
            try:
                plan_data = pending_q.get_nowait()
            except Exception:
                return
        if not isinstance(plan_data, dict) or plan_data.get('session_id') != self._session_id:
            return
        if (getattr(self, '_projected_plan_key', None) == (self._session_id, plan_data.get('plan_id'))
                and self._active_plan_viewer is not None):
            return
        try:
            plan_key = (self._session_id, plan_data.get('plan_id'))
            index = -1
            for position in range(self.chat_layout.count()):
                previous = self.chat_layout.itemAt(position).widget()
                if getattr(previous, '_plan_projection_key', None) != plan_key:
                    continue
                index = position
                if previous.get_plan_data() == plan_data:
                    self._active_plan_viewer = previous
                    self._projected_plan_key = plan_key
                    return
                break
            if index < 0 and self._streaming_plan_card is not None:
                # ★ 原地升级：在流式骨架上补充 DAG + 按钮
                card = self._streaming_plan_card
                card.finalize_with_data(plan_data)
                card.planConfirmed.connect(self._on_plan_confirmed)
                self._active_plan_viewer = card
                self._streaming_plan_card = None  # 不再追踪为流式卡片
            else:
                # 边缘情况：没有流式卡片时直接创建 PlanViewer
                viewer = PlanViewer(plan_data, parent=self.chat_container)
                viewer.planConfirmed.connect(self._on_plan_confirmed)
                self._active_plan_viewer = viewer
                if index >= 0:
                    self.chat_layout.removeWidget(previous)
                    previous.deleteLater()
                self.chat_layout.insertWidget(index if index >= 0 else self.chat_layout.count() - 1, viewer)
            self._active_plan_viewer.planRejected.connect(lambda: self._on_plan_rejected(plan_key))
            self._active_plan_viewer._plan_projection_key = plan_key
            self._projected_plan_key = plan_key
            if index < 0:
                self._scroll_to_bottom(force=True)
        except Exception as e:
            print(f"[Plan] Render PlanViewer error: {e}")

    @QtCore.Slot(str)
    def _on_plan_created(self, session_id: str):
        if session_id and session_id == self._session_id:
            self._restore_plan_projection()
            if session_id == self._agent_session_id:
                self._showGenerating.emit()

    @QtCore.Slot(str, str, str, str, str)
    def _on_update_plan_step(self, session_id: str, plan_id: str, step_id: str, status: str, result_summary: str):
        """主线程：更新 PlanViewer 卡片中的步骤状态"""
        if not session_id or session_id != self._session_id:
            return
        plan = self._restore_plan_projection()
        if self._active_plan_viewer and self._projected_plan_key == (session_id, plan_id):
            try:
                if plan and plan.get('plan_id') == plan_id and hasattr(self._active_plan_viewer, '_plan'):
                    self._active_plan_viewer._plan['task_acceptance'] = plan.get('task_acceptance', {})
                if step_id:
                    self._active_plan_viewer.update_step_status(step_id, status, result_summary)
                else:
                    self._active_plan_viewer._refresh_ui()
            except Exception as e:
                print(f"[Plan] Update step UI error: {e}")

    def _continue_yolo_plan(self, session_id, result):
        # Consume the exact draft produced by this completed planning run only once.
        run = self._harness_state
        plan_id = run.yolo_plan_id
        if (not plan_id or run.yolo_mode is not True or self._yolo_mode is not True
                or not session_id or session_id != run.session_id or session_id != self._session_id
                or result.get("ok") is not True or result.get("stopped") or result.get("stop_reason")
                or run.audit_state.get("degraded") or self.client.is_stop_requested()
                or getattr(self, "_pending_user_switch", None)):
            run.yolo_plan_id = ""
            self._addStatus.emit(tr("ai.yolo_plan_skipped"))
            return
        self._on_plan_confirmed({"session_id": session_id, "plan_id": plan_id}, automatic=True)

    def _on_plan_confirmed(self, plan_data: dict, *, automatic=False):
        """Start execution through the same identity, selection and quality gates."""
        from .runtime_state_mixin import run_admission_closed
        if automatic:
            run = self._harness_state
            expected, run.yolo_plan_id = run.yolo_plan_id, ""
            if not expected or plan_data.get('plan_id') != expected or run.writes_paused:
                return
        if run_admission_closed(self):
            return
        if pending_paused(self, plan=True):
            if not automatic:
                self._show_toast("计划已暂停。请先明确请求执行当前计划，再核对并确认。")
            return
        # Validate before the manager changes the persisted draft status. Tool
        # output, a generated title and a later user turn cannot approve it.
        user_message = self._latest_user_message()
        intent = task_intent(user_message)
        limits = restrictions(user_message, intent=intent) if isinstance(user_message, str) else frozenset()
        if automatic and (limits or intent not in AUTO_PLAN_INTENTS
                          or user_message != getattr(self, '_current_user_message', user_message)):
            self._addStatus.emit(tr("ai.yolo_plan_skipped"))
            return
        if "create_plan" in limits or "*" in limits:
            self._show_toast("当前请求未授权执行计划，请先明确执行范围。")
            return
        try:
            from .scene_actions import same_targets
            options = {}
            sessions = getattr(self, '_sessions', {})
            state = sessions.get(self._session_id, {})
            if self._session_id in sessions and not plan_data.get("plan_id"):
                raise StalePlanTarget()
            if plan_data.get('plan_id'):
                if plan_data.get('session_id') != self._session_id:
                    raise StalePlanTarget()
                options = {'expected_id': plan_data['plan_id'], 'selection_check': same_targets}
                if not automatic and state.get("renew_plan_id") == plan_data["plan_id"]:
                    if intent not in RENEWAL_INTENTS:
                        raise StalePlanTarget()
                    options["renewed"] = True
                elif not automatic and state.get("review_plan") != (self._session_id, plan_data["plan_id"]):
                    self._show_toast("请先明确请求执行当前草稿，再核对并确认。")
                    return
            if automatic:
                options["automatic"] = True
            plan_data = self._get_plan_manager().confirm_plan(self._session_id, **options)
        except StalePlanTarget:
            self._show_toast(tr('scene.changed'))
            return
        except Exception as exc:
            print(f"[Plan] Confirm failed: {exc}")
            if automatic:
                self._addStatus.emit(tr("ai.yolo_plan_skipped"))
                return
            QtWidgets.QMessageBox.critical(
                self,
                "Plan Confirm Failed",
                "Plan confirmation could not be saved. Please try again.",
            )
            return
        if not plan_data:
            return
        self._plan_handoff = plan_data
        state.pop("retry_turn", None)
        state.pop('renew_plan_id', None)
        state.pop('review_plan', None)
        self._plan_phase = 'executing'
        # Plan 已确认后使用 Agent 执行；同步顶部模式控件及其内部状态。
        if hasattr(self, 'mode_combo'):
            self.mode_combo.setCurrentIndex(0)
        # 禁用 PlanViewer 按钮（防止重复点击）
        if self._active_plan_viewer:
            self._active_plan_viewer.set_confirmed()

        # A model-generated plan title is not user consent to capture a panel.
        exec_msg = tr('ai.yolo_plan_msg' if automatic else 'ai.plan_confirmed_msg',
                      plan_data.get('title', 'Plan'))
        self._conversation_history.append({
            'role': 'user', 'content': exec_msg
        })

        self._start_agent_run({
            'use_agent': True,
            'plan_mode': False,
            'execution_context': {
                'type': 'confirmed_plan',
                'plan_data': plan_data,
            },
        }, user_message=user_message)

    def _on_plan_rejected(self, plan_key=None):
        """用户点击 Reject 按钮 → 持久化拒绝并保留 Plan 文件"""
        try:
            if plan_key and (plan_key[0] != self._session_id or not plan_key[1]):
                return
            plan = self._get_plan_manager().reject_plan(self._session_id, expected_id=plan_key[1] if plan_key else None)
        except StalePlanTarget:
            return
        except Exception as exc:
            print(f"[Plan] Reject failed: {exc}")
            QtWidgets.QMessageBox.critical(
                self,
                "Plan Reject Failed",
                "Plan rejection could not be saved. Please try again.",
            )
            return
        if not plan:
            return
        self._plan_phase = 'idle'
        if self._active_plan_viewer:
            self._active_plan_viewer.set_rejected()
        self._active_plan_viewer = None
        self._projected_plan_key = None

    # ------------------------------------------------------------------
    # Plan 续接：检测 AI 提前终止但 Plan 未完成
    # ------------------------------------------------------------------

    #: 最多续接次数上限（类常量，改这里即可调整全局行为）
    _MAX_PLAN_RESUMES: int = 5

    def _init_plan_resume_state(self) -> None:
        """每次 Plan 执行开始前调用，重置续接计数器。"""
        self._plan_resume_count: int = 0
        self._last_resume_done_count: int = -1
        self._reviewed_revision = None

    def _check_plan_resume(self):
        """检查 Plan 是否有未完成步骤，返回续接消息字符串或 None。

        由 agent_loop_stream 的 on_plan_incomplete 回调调用（每轮 AI 输出
        纯文本时触发）。提取自 _run_agent 的内联闭包，逻辑和状态均在此方法
        内管理，便于单独测试和审计。

        退出条件（返回 None，不再续接）：
          - 续接次数已达 _MAX_PLAN_RESUMES
          - 全部步骤已执行，且无需复核或相同写入版本已复核
          - done_count 未增长（AI 卡死，防死循环）
          - 无 pending/running 步骤

                running 步骤只用于续接提示；没有工具结果证据时绝不自动完成。
        """
        limits = restrictions(getattr(self, '_current_user_message', '') or '')
        if (pending_paused(self, plan=True) or limits.intersection({"*", "create_plan"})
                or getattr(getattr(self, "_harness_state", None), "plan_approval_pending", False) is True
                or getattr(getattr(self, "_harness_state", None), "writes_paused", False) is True):
            return None
        if self._plan_resume_count >= self._MAX_PLAN_RESUMES:
            print(f"[Plan] 续接次数已达上限 ({self._MAX_PLAN_RESUMES})，停止续接")
            return None
        try:
            plan_manager = self._get_plan_manager()
            session_id = getattr(self, '_agent_session_id', None) or self._session_id
            plan = plan_manager.load_plan(session_id)
            if not plan:
                return None
            steps = plan.get('steps', [])
            if not steps:
                return None

            done_count = sum(1 for s in steps if s.get('status') == 'done')
            total = len(steps)

            if done_count >= total:
                evidence = getattr(getattr(self, '_run_progress', None), 'evidence', None)
                if (evidence and evidence.checks and evidence.report()['status'] != 'passed'
                        and self._reviewed_revision != evidence.writes):
                    self._reviewed_revision = evidence.writes
                    self._plan_resume_count += 1
                    return evidence.review_prompt()
                return None

            # done_count 未增长 → AI 卡死，停止防死循环
            if done_count == self._last_resume_done_count:
                print(f"[Plan] done_count 没有增长 ({done_count}/{total})，停止续接防止死循环")
                return None
            self._last_resume_done_count = done_count

            runtime = PlanRuntime()
            ready_steps = runtime.next_ready_steps(plan)
            running_steps = [s for s in steps if s.get('status') == 'running']
            pending_steps = running_steps or ready_steps
            if not pending_steps:
                return None

            self._plan_resume_count += 1
            pending_names = ', '.join(
                f'"{s.get("title", s.get("description", s["id"]))}"'
                for s in pending_steps[:5]
            )
            plan_ctx = plan_manager.get_plan_for_context(session_id)
            resume_msg = (
                f"[Plan Incomplete] 计划尚未完成！已完成 {done_count}/{total} 步。\n"
                f"未完成步骤: {pending_names}\n"
                f"请立即继续执行下一个未完成的步骤。不要停止，不要总结，继续调用工具执行。\n"
            )
            if plan_ctx:
                resume_msg += f"\n{plan_ctx}"
            return resume_msg
        except Exception as e:
            print(f"[Plan] _check_plan_resume error: {e}")
            return None
