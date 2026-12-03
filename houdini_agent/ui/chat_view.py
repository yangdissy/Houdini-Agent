# -*- coding: utf-8 -*-
"""
Chat View — 对话显示和滚动逻辑

从 ai_tab.py 中拆分出的 Mixin，负责：
- 对话区域消息添加
- 滚动控制
- Toast 消息显示
"""

from datetime import datetime, timezone
from uuid import uuid4
from weakref import WeakValueDictionary

from houdini_agent.qt_compat import QtWidgets, QtCore, QtGui
from houdini_agent.utils import reply_feedback as feedback
from .cursor_chat_widgets import (
    AIResponse,
    ClickableImageLabel,
    StatusLine,
    UserMessage,
)


class ChatViewMixin:
    """对话显示、滚动逻辑"""

    def _add_user_message(self, text: str, images: list = None):
        """添加用户消息（可含图片缩略图，点击可放大）"""
        msg = UserMessage(text, self.chat_container)
        self.chat_container._feedback_request = text
        # 如果有图片，在消息下方添加可点击的缩略图
        if images:
            img_row = QtWidgets.QHBoxLayout()
            img_row.setSpacing(4)
            img_row.setContentsMargins(12, 0, 12, 4)
            for b64_data, _mt, thumb in images:
                # 从 base64 还原完整 pixmap 用于放大预览
                full_pixmap = QtGui.QPixmap()
                if not full_pixmap.loadFromData(__import__('base64').b64decode(b64_data)) or full_pixmap.isNull():
                    # ★ 图片数据无效则跳过，避免空 pixmap 进入布局触发崩溃
                    continue
                thumb_scaled = thumb.scaled(48, 48, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation)
                lbl = ClickableImageLabel(thumb_scaled, full_pixmap)
                lbl.setObjectName("imgThumb")
                img_row.addWidget(lbl)
            img_row.addStretch()
            msg.layout().addLayout(img_row)
        self.chat_layout.insertWidget(self.chat_layout.count() - 1, msg)
        self._scroll_to_bottom(force=True)  # 用户发消息，强制滚到底部

    def _add_ai_response(self) -> AIResponse:
        """添加 AI 回复块"""
        response = AIResponse(
            self.chat_container,
            session_node_map=getattr(self, '_session_node_map', {}),
        )
        response.createWrangleRequested.connect(self._on_create_wrangle)
        response.nodePathClicked.connect(self._navigate_to_node)
        if not hasattr(self, '_feedback_responses'):
            self._feedback_responses = WeakValueDictionary()
        response._feedback_token = uuid4().hex
        self._feedback_responses[response._feedback_token] = response
        response._feedback_origin = (getattr(self, '_username', ''), self._session_id,
                                     getattr(self.chat_container, '_feedback_request', ''))
        response.feedbackReady.connect(lambda resp=response: self._prepare_feedback(resp))
        if not hasattr(self, '_feedback_sync_timer'):
            self._feedback_sync_timer = QtCore.QTimer(self)
            self._feedback_sync_timer.timeout.connect(feedback.sync_background)
            self._feedback_sync_timer.start(60000)
            feedback.sync_background()
        response.feedbackGiven.connect(
            lambda positive, resp=response: self._on_user_feedback(resp, positive)
        )
        self.chat_layout.insertWidget(self.chat_layout.count() - 1, response)
        self._current_response = response
        self._scroll_to_bottom(force=True)
        return response

    def _is_user_scrolled_up(self) -> bool:
        """检查用户是否在查看历史（滚动条不在底部）"""
        scrollbar = self.scroll_area.verticalScrollBar()
        # 如果滚动条位置距离底部超过 100 像素，认为用户在查看历史
        return scrollbar.maximum() - scrollbar.value() > 100

    def _scroll_to_bottom(self, force: bool = False):
        """滚动到底部，但尊重用户的查看位置（带节流防止事件循环过载）
        
        Args:
            force: 强制滚动（用于新消息）；可抢占正在等待的定时器
        """
        if not force and self._is_user_scrolled_up():
            return
        if not hasattr(self, '_scroll_timer'):
            self._scroll_timer = QtCore.QTimer(self)
            self._scroll_timer.setSingleShot(True)
            self._scroll_timer.setInterval(60)
            self._scroll_timer.timeout.connect(self._do_scroll)
        # force 可抢占已有定时器（restart），普通请求不重复触发
        if force or not self._scroll_timer.isActive():
            self._scroll_timer.start()
    
    def _do_scroll(self):
        """实际执行滚动"""
        try:
            sb = self.scroll_area.verticalScrollBar()
            sb.setValue(sb.maximum())
        except RuntimeError:
            pass  # 控件可能已销毁
    
    def _scroll_agent_to_bottom(self, force: bool = False):
        """滚动 agent 所在的 session（如果正在显示则滚动，否则跳过）"""
        # 只有当前显示的 session 就是 agent session 时才滚动
        if self._agent_session_id and self._agent_session_id != self._session_id:
            return  # agent 在后台 session 跑，不要干扰用户正在看的 session
        self._scroll_to_bottom(force=force)
    
    def _show_toast(self, text: str, duration_ms: int = 3000):
        """在聊天区域底部显示临时提示，自动消失"""
        toast = StatusLine(text)
        # ★ 必须用 insertWidget 插到 stretch 之前，
        #   否则 addWidget 会放到 stretch 之后，导致后续消息也在 stretch 后面产生空白间隙
        self.chat_layout.insertWidget(self.chat_layout.count() - 1, toast)
        self._scroll_to_bottom(force=True)
        def _remove():
            try:
                self.chat_layout.removeWidget(toast)
                toast.setParent(None)
                toast.deleteLater()
            except RuntimeError:
                pass
        QtCore.QTimer.singleShot(duration_ms, _remove)

    # ---------- 用户反馈（👍/👎）----------

    def _on_episodic_recorded(self, episodic_id: str, response_token: str):
        """主线程：任务反思完成，把 episodic_id 绑到当前 AI 回复块上。"""
        resp = getattr(self, '_feedback_responses', {}).get(response_token)
        if resp is None:
            return
        try:
            resp._episodic_id = episodic_id
            # 若用户在 episodic 就绪前就点了按钮，此刻补应用
            pending = getattr(resp, '_pending_feedback', None)
            if pending is not None:
                resp._pending_feedback = None
                self._apply_user_feedback(resp, pending)
        except RuntimeError:
            pass

    def _prepare_feedback(self, resp):
        if hasattr(resp, '_feedback_id'):
            return
        origin = resp._feedback_origin
        answer = resp._clean_content(resp._content)
        layout = resp.parentWidget().layout()
        preceding = [layout.itemAt(index).widget() for index in range(layout.indexOf(resp))]
        occurrence = sum(isinstance(other, AIResponse) and getattr(other, '_feedback_origin', None) == origin
                         and other._clean_content(other._content) == answer for other in preceding)
        resp._feedback_id = feedback.reply_key(*origin, answer, occurrence)
        try:
            previous = feedback.last_vote(resp._feedback_id, feedback.local_outbox())
        except (OSError, ValueError) as exc:
            resp.show_warning(f'无法读取反馈：{exc}')
            return
        resp._feedback_saved = previous
        resp._set_feedback_state(previous.get('positive'))
        if previous.get('positive') is False:
            resp._feedback_reason.setCurrentText(previous.get('reason') or '原因（可选）')
            resp._feedback_note.setText(previous.get('note') or '')

    def _on_user_feedback(self, resp, positive):
        """主线程：用户在某条 AI 回复上点了 👍/👎。"""
        if resp is None:
            return
        self._prepare_feedback(resp)
        previous = getattr(resp, '_feedback_saved', {})
        username, session, request = resp._feedback_origin
        reason = resp._feedback_reason.currentText() if positive is False and resp._feedback_reason.currentIndex() > 0 else ''
        note = resp._feedback_note.text().strip() if positive is False else ''
        try:
            record = dict(reply_id=resp._feedback_id, revision=(previous.get('revision') or 0) + 1,
                          positive=positive, reason=reason, note=note, username=username, session=session,
                          updated=datetime.now(timezone.utc).isoformat(), request=request,
                          answer=resp._clean_content(resp._content), calls=list(resp._feedback_calls),
                          version=feedback.app_version())
            feedback.enqueue(record, feedback.local_outbox())
        except (OSError, ValueError) as exc:
            resp._set_feedback_state(previous.get('positive'))
            resp.show_warning(f'反馈未保存：{exc}')
            return
        resp._feedback_saved = record
        feedback.sync_background()
        self._show_toast('反馈已在本机保存，将自动同步' if positive is not None else '反馈已撤回，将自动同步', 1500)
        if positive is None:
            resp._pending_feedback = None
            return
        if previous.get('positive') is positive:
            return
        episodic_id = getattr(resp, '_episodic_id', None)
        if episodic_id is None:
            # 反思尚未完成，先存 pending，等 _on_episodic_recorded 补应用
            resp._pending_feedback = positive
            return
        self._apply_user_feedback(resp, positive)

    def _apply_user_feedback(self, resp, positive: bool):
        """实际调用 reward engine 修正该回复对应的 episodic 记忆。"""
        episodic_id = getattr(resp, '_episodic_id', None)
        if not episodic_id or not getattr(self, '_memory_initialized', False):
            return
        engine = getattr(self, '_reward_engine', None)
        if engine is None:
            return
        try:
            result = engine.apply_user_feedback(episodic_id, positive)
            if result.get('error'):
                print(f"[Feedback] 应用反馈失败: {result['error']}")
                return
            tracker = getattr(self, '_growth_tracker', None)
            if tracker is not None:
                growth_result = tracker.apply_user_feedback(episodic_id, positive)
                if growth_result.get('error'):
                    print(f"[Feedback] 同步成长指标失败: {growth_result['error']}")
                    return
        except Exception as e:
            print(f"[Feedback] 应用反馈异常: {e}")
