"""The selection strip is a view of the live Houdini scene, never a source of authority."""
from houdini_agent.qt_compat import QtCore, QtWidgets
from ..core import scene_actions as actions
from .i18n import get_language, tr


class NodeContextBar(QtWidgets.QFrame):
    refreshRequested = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('NodeContextBar')
        self._tab = parent
        self._selection = None
        self._key = None
        self._closed = False
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(650)
        self._timer.timeout.connect(self.refresh)
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(8, 3, 8, 4)
        outer.setSpacing(3)
        head = QtWidgets.QHBoxLayout()
        self.path_label = QtWidgets.QLabel()
        self.path_label.setObjectName('ctxPathLabel')
        self.path_label.setTextFormat(QtCore.Qt.PlainText)
        self.path_label.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
        head.addWidget(self.path_label, 1)
        self.sel_label = QtWidgets.QLabel()
        self.sel_label.setObjectName('ctxSelLabel')
        head.addWidget(self.sel_label)
        self.reload = QtWidgets.QPushButton('↻')
        self.reload.setObjectName('ctxRefreshBtn')
        self.reload.setFixedSize(24, 22)
        self.reload.clicked.connect(lambda: self.refreshRequested.emit())
        head.addWidget(self.reload)
        outer.addLayout(head)

        row = QtWidgets.QHBoxLayout()
        row.setSpacing(4)
        self.local = self._button(row, self._inspect)
        self.ask = self._button(row, self._ask)
        self.plan = self._button(row, self._preview)
        outer.addLayout(row)
        self.details = QtWidgets.QPlainTextEdit()
        self.details.setObjectName('selectionDetails')
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(106)
        self.details.setMinimumHeight(68)
        self.details.hide()
        outer.addWidget(self.details)

        self.editor = QtWidgets.QWidget()
        form = QtWidgets.QVBoxLayout(self.editor)
        form.setContentsMargins(0, 2, 0, 0)
        form.setSpacing(4)
        self.goal = QtWidgets.QLineEdit()
        self.goal.setObjectName('selectionGoal')
        self.goal.setMaxLength(500)
        self.goal.textEdited.connect(self._remember_goal)
        self.goal.textChanged.connect(lambda text: self.submit.setEnabled(bool(text.strip())))
        form.addWidget(self.goal)
        self.hint = QtWidgets.QLabel()
        self.hint.setObjectName('selectionHint')
        self.hint.setWordWrap(True)
        self.hint.setTextFormat(QtCore.Qt.PlainText)
        form.addWidget(self.hint)
        controls = QtWidgets.QHBoxLayout()
        self.cancel = self._button(controls, self._cancel)
        self.submit = self._button(controls, self._submit)
        self.submit.setObjectName('selectionSubmit')
        form.addLayout(controls)
        self.editor.hide()
        outer.addWidget(self.editor)
        self._render(None, False)

    def _button(self, row, slot):
        button = QtWidgets.QPushButton()
        button.setObjectName('selectionAction')
        button.setCursor(QtCore.Qt.PointingHandCursor)
        button.clicked.connect(slot)
        row.addWidget(button, 1)
        return button

    def showEvent(self, event):
        super().showEvent(event)
        if not self._closed:
            self._timer.start()
            self.refresh()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def shutdown(self):
        self._closed = True
        self._timer.stop()

    def _busy(self):
        return (self._closed or self._tab is None or getattr(self._tab, '_main_thread_busy', False)
                or getattr(self._tab, '_agent_session_id', None) is not None
                or getattr(self._tab, '_host_recovery_required', False))

    def refresh(self, force=False):
        if self._closed:
            return
        busy = self._busy()
        selection = self._selection if busy else actions.current_selection()
        key = (selection, busy, get_language(), getattr(self._tab, '_session_id', None))
        if not force and key == self._key:
            return
        self._key = key
        self._dismiss()
        self._selection = selection
        self._render(selection, busy)

    def _render(self, selection, busy):
        kind = selection.kind if selection else 'node'
        label = tr('scene.none')
        count = ''
        if selection:
            node = selection.targets[0]
            label = node.path
            if selection.count == 1:
                count = node.type_name
            elif selection.count:
                count = tr('scene.count', selection.count)
            else:
                count = tr('scene.network')
        self._label = label
        self.path_label.setToolTip(selection.describe() if selection else label)
        self.sel_label.setTextFormat(QtCore.Qt.PlainText)
        self.sel_label.setToolTip(count)
        self.sel_label.setText(self.sel_label.fontMetrics().elidedText(
            tr('scene.busy') if busy else count, QtCore.Qt.ElideRight, 106))
        self._elide()
        self.reload.setToolTip(tr('scene.refresh'))
        self.reload.setEnabled(not busy)
        self.local.setEnabled(bool(selection) and not busy)
        self.local.setText(tr('scene.local'))
        self.local.setToolTip(tr('scene.local_tip'))
        limited = selection and selection.count > actions.MAX_TARGETS
        for button in (self.ask, self.plan):
            button.setEnabled(bool(selection) and not busy and not limited)
        limit = tr('scene.limit', actions.MAX_TARGETS) if limited else ''
        self.ask.setText(tr('scene.' + kind + '.ask'))
        self.ask.setToolTip(limit or tr('scene.ask_tip', tr('scene.' + kind + '.question')))
        self.plan.setText(tr('scene.plan'))
        self.plan.setToolTip(limit or tr('scene.plan_tip'))
        self.cancel.setText(tr('scene.cancel'))
        self.submit.setText(tr('scene.submit'))
        self.goal.setPlaceholderText(tr('scene.goal'))
        self.goal.setAccessibleName(tr('scene.goal'))

    def _elide(self):
        self.path_label.setText(self.path_label.fontMetrics().elidedText(
            self._label, QtCore.Qt.ElideLeft, max(1, self.path_label.width())))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _state(self):
        return self._tab._sessions.get(self._tab._session_id, {})

    def _remember_goal(self, text):
        self._state()['scene_goal'] = (self._selection, text)

    def _cancel(self):
        self._state().pop('scene_goal', None)
        self._dismiss()

    def _dismiss(self):
        self.details.hide()
        self.editor.hide()
        self.goal.clear()
        self.local.setText(tr('scene.local'))

    def _valid(self):
        old = self._key
        self.refresh()
        if self._busy() or not self._selection:
            return False
        if self._key != old:
            self._tab._show_toast(tr('scene.changed'))
            return False
        return True

    def _inspect(self):
        if not self._valid():
            return
        was_open = not self.details.isHidden()
        self._dismiss()
        if was_open:
            return
        try:
            import hou
            text = actions.inspect_local(self._selection, hou, tr)
        except Exception:
            self._tab._show_toast(tr('scene.changed'))
            return
        self.details.setPlainText(text)
        self.details.show()
        self.local.setText(tr('scene.hide'))

    def _ask(self):
        if self._valid() and actions.start_action(self._tab, self._selection):
            self.refresh()

    def _preview(self):
        if not self._valid():
            return
        if not self.editor.isHidden():
            self.goal.setFocus()
            return
        self._dismiss()
        target, goal = self._state().get('scene_goal', (None, ''))
        self.goal.setText(goal if target == self._selection else tr('scene.' + self._selection.kind + '.goal'))
        if self._selection.count > 1:
            scope = tr('scene.multi_scope', self._selection.count)
        else:
            path = self._selection.targets[0].path
            scope = tr('scene.scope', self.fontMetrics().elidedText(path, QtCore.Qt.ElideLeft, 196))
        self.hint.setText(tr('scene.preview', scope))
        self.hint.setToolTip(self._selection.describe())
        self.editor.show()
        self.goal.setFocus()
        self.goal.selectAll()

    def _submit(self):
        if self._valid() and not self.editor.isHidden():
            if actions.start_action(self._tab, self._selection, self.goal.text()):
                self._cancel()
                self.refresh()
