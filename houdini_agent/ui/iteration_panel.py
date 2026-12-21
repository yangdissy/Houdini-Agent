"""Compact controls for the active session's pending edits and interrupted turn."""
import base64
import logging

from ..qt_compat import QtCore, QtGui, QtWidgets
from ..core import iteration, run_recovery
from .i18n import tr


def _button(row, key, slot, primary=False):
    button = QtWidgets.QPushButton()
    button.setObjectName('selectionSubmit' if primary else 'selectionAction')
    button.setProperty('translation', key)
    button.setCursor(QtCore.Qt.PointingHandCursor)
    button.clicked.connect(lambda: slot())
    row.addWidget(button)
    return button


def _line(layout):
    row = QtWidgets.QHBoxLayout()
    row.setSpacing(4)
    layout.addLayout(row)
    return row


def _hint(row):
    label = QtWidgets.QLabel()
    label.setObjectName('selectionHint')
    label.setTextFormat(QtCore.Qt.PlainText)
    label.setWordWrap(True)
    row.addWidget(label, 1)
    return label


class IterationPanel(QtWidgets.QFrame):
    def __init__(self, tab):
        super().__init__(tab)
        self.tab = tab
        self.track = self.proposal = None
        self.entries = []
        self.images = []
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(8, 2, 8, 4)
        layout.setSpacing(4)
        row = _line(layout)
        self.report = _hint(row)
        self.review = _button(row, 'review', lambda: run_recovery.review(tab), True)
        self.dismiss = _button(row, 'dismiss', self._dismiss)
        self.target = QtWidgets.QComboBox()
        self.target.setObjectName('iterationTarget')
        self.target.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.target.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        self.target.currentIndexChanged.connect(self._select)
        layout.addWidget(self.target)
        row = _line(layout)
        self.less = _button(row, 'less', lambda: self._preview(-1))
        self.more = _button(row, 'more', lambda: self._preview(1))
        self.compare = _button(row, 'compare', self._compare)
        self.back = _button(row, 'back', lambda: self._run(self.track.back))
        row = _line(layout)
        self.hint = _hint(row)
        self.apply = _button(row, 'apply', self._apply, True)
        self.cancel = _button(row, 'cancel', self._reset)
        self.details = QtWidgets.QPlainTextEdit()
        self.details.setObjectName('selectionDetails')
        self.details.setReadOnly(True)
        self.details.setFixedHeight(102)
        layout.addWidget(self.details)
        row = _line(layout)
        self.pin = _button(row, 'pin', lambda: self._capture(0))
        self.capture = _button(row, 'capture', lambda: self._capture(1))
        self.thumbs = _line(layout)
        self.hide()

    def _dismiss(self):
        self.tab._sessions[self.tab._session_id]['dismissed_recovery'] = True
        self.refresh()

    def refresh(self):
        tab = self.tab
        for button in self.findChildren(QtWidgets.QPushButton):
            button.setText(tr('tune.' + button.property('translation')))
        state = getattr(tab, '_sessions', {}).get(getattr(tab, '_session_id', None), {})
        progress = state.get('recovery') if not state.get('dismissed_recovery') else None
        for widget in (self.report, self.review, self.dismiss):
            widget.setVisible(bool(progress))
        if progress:
            self.report.setText(progress.summary())
            self.report.setToolTip('\n'.join(progress.recent))
            self.review.setText(tr('tune.retry' if progress.read_only else 'tune.review'))
            self.review.setEnabled(iteration.available(tab))
        previous = self.entries[0][0] if self.entries else None
        self.entries = list(iteration.pending(tab))
        self.target.blockSignals(True)
        self.target.clear()
        index = 0
        for i, (label, _, paths, snap) in enumerate(self.entries):
            if self.track and label is self.track.label and self.entries[0][0] is previous:
                index = i
            version = len(label._versions.versions) if hasattr(label, '_versions') else 1
            value = str(snap['new_value']).split('\n')[0]
            value = value[:29] + '…' if len(value) > 30 else value
            self.target.addItem('V{}  ·  {}   {}   ·   {}'.format(
                version, snap['param_name'], value, paths[0]))
            self.target.setItemData(i, paths[0] + '/' + snap['param_name'], QtCore.Qt.ToolTipRole)
        self.target.setCurrentIndex(index)
        self.target.blockSignals(False)
        self._select(self.target.currentIndex())
        self.setVisible(bool(self.entries or progress))

    def _select(self, index):
        track = None
        if index >= 0:
            entry = self.entries[index]
            label = entry[0]
            if not hasattr(label, '_versions'):
                label._versions = iteration.Versions(entry)
            track = label._versions
        if self.track is not track:
            self.images.clear()
        self.track = track
        self.target.setToolTip(self.target.currentData(QtCore.Qt.ToolTipRole) or '')
        self._reset()
        for widget in (self.target, self.less, self.more, self.back, self.compare):
            widget.setVisible(bool(track))
        if not track:
            return
        ready = iteration.available(self.tab)
        write = ready and self.tab._agent_mode and not self.tab._plan_mode
        self.compare.setEnabled(ready)
        self.back.setEnabled(write and not track.blocked)
        current = track.snap['new_value']
        numeric = type(current) is float or (
            isinstance(current, list) and all(type(n) is float for n in current))
        for button, direction in ((self.less, -1), (self.more, 1)):
            enabled = write and not track.blocked and track.versions[-1][0] + direction in range(1, 9)
            button.setEnabled(enabled and numeric)
            button.setToolTip(tr('tune.direction' if button.isEnabled() else 'tune.unsupported'))
        if not ready or not write or track.blocked:
            self._say(tr('tune.busy' if not ready else 'tune.audit' if track.blocked else 'tune.mode'))

    def _reset(self):
        self.proposal = None
        self.details.clear()
        self.hint.clear()
        for widget in (self.details, self.hint, self.apply, self.cancel, self.pin, self.capture):
            widget.hide()
        while self.thumbs.count():
            widget = self.thumbs.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()

    def _say(self, text):
        self.hint.setText(text)
        self.hint.show()

    def _preview(self, direction):
        self._reset()
        try:
            import hou
            self.track.check(self.tab)
            iteration.inspect_value(hou, self.track.snap)
        except Exception:
            self._say(tr('tune.conflict'))
            return
        try:
            self.proposal = self.track.preview(self.tab, direction)
        except Exception:
            self._say(tr('tune.unsupported'))
            return
        self._say(tr('tune.preview', self.track.snap['new_value'], self.proposal[2]))
        self.apply.show()
        self.cancel.show()

    def _apply(self):
        if self.proposal:
            self._run(lambda tab: self.track.apply(tab, self.proposal))

    def _run(self, action):
        if getattr(self.tab, '_iteration_busy', False):
            return
        self.tab._iteration_busy = True
        try:
            ok = action(self.tab)
        except iteration.Conflict:
            ok = False
        except Exception:
            logging.getLogger(__name__).exception('Could not verify local parameter edit')
            ok = False
        finally:
            self.tab._iteration_busy = False
            self.refresh()
        if not ok and self.track and not self.track.blocked:
            self._say(tr('tune.conflict'))

    def _compare(self):
        if not self.details.isHidden():
            self._select(self.target.currentIndex())
            return
        self._reset()
        if not iteration.available(self.tab):
            return
        snap = self.track.snap
        lines = [snap['node_path'] + '/' + snap['param_name'],
                 '{}   {}'.format(tr('tune.original'), snap['old_value'])]
        for number, (_, version) in enumerate(self.track.versions, 1):
            lines.append('V{}   {}'.format(number, version['new_value']))
        try:
            import hou
            iteration.inspect_value(hou, snap)
        except Exception:
            self._say(tr('tune.verified'))
        else:
            lines.append('{}   {}'.format(tr('tune.current'), snap['new_value']))
            self._show_images()
        self.details.setPlainText('\n'.join(lines))
        self.details.show()

    def _capture(self, slot):
        if not iteration.available(self.tab) or slot > len(self.images):
            return
        try:
            import hou
            track = self.track
            snap = track.snap
            iteration.inspect_value(hou, snap)
            result = self.tab.mcp.execute_tool('capture_viewport', {
                'width': 640, 'height': 360, 'target_path': snap['node_path']}, mode='ask')
            if self.track is not track or not iteration.available(self.tab):
                return
            iteration.inspect_value(hou, snap)
            pixmap = QtGui.QPixmap()
            if not result.get('success') or not pixmap.loadFromData(base64.b64decode(result['_viewport_image'])):
                raise ValueError()
            item = (pixmap, result['fingerprint'], str(snap['new_value'])[:80])
        except Exception:
            self._say(tr('tune.failed'))
            return
        self.images[slot:] = [item]
        self._reset()
        self._compare()

    def _show_images(self):
        from .cursor_chat_widgets import ClickableImageLabel
        from ..utils.mcp.client import compare_capture_fingerprints
        self.pin.show()
        self.capture.show()
        self.capture.setEnabled(bool(self.images))
        self._say(tr('tune.visual'))
        if len(self.images) == 2:
            check = compare_capture_fingerprints(self.images[0][1], self.images[1][1])
            if check['status'] != 'comparable':
                self._say(tr('tune.mismatch'))
        for letter, (pixmap, info, value) in zip('AB', self.images):
            thumb = pixmap.scaled(114, 70, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation)
            image = ClickableImageLabel(thumb, pixmap)
            image.setToolTip('{}  ·  {}  ·  F{}'.format(letter, value, info.get('frame')))
            badge = QtWidgets.QLabel(letter)
            badge.setObjectName('selectionHint')
            self.thumbs.addWidget(badge)
            self.thumbs.addWidget(image, 1)
