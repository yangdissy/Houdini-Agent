# -*- coding: utf-8 -*-
"""Read and triage shared reply feedback without blocking the DCC event loop."""
import json
from concurrent.futures import ThreadPoolExecutor

from houdini_agent.qt_compat import QtCore, QtWidgets
from houdini_agent.utils import reply_feedback as feedback


def show_inbox(parent, developer, username):
    inbox = feedback.shared_inbox()
    labels = {'pending': '待核实', 'confirmed': '已确认', 'fixed': '已修复'}
    dialog = QtWidgets.QDialog(parent)
    dialog.setWindowTitle('组员反馈收件箱' if developer else '我的反馈')
    dialog.resize(850, 540)
    layout = QtWidgets.QVBoxLayout(dialog)
    table = QtWidgets.QTreeWidget()
    table.setRootIsDecorated(False)
    table.setHeaderLabels(['时间 (UTC)', '反馈', '原因', '测试版本', '处理进展'])
    layout.addWidget(table)
    detail = QtWidgets.QPlainTextEdit()
    detail.setReadOnly(True)
    layout.addWidget(detail)
    actions = QtWidgets.QHBoxLayout()
    layout.addLayout(actions)
    status = QtWidgets.QComboBox()
    version = QtWidgets.QLineEdit()
    save = QtWidgets.QPushButton('保存处理进展')
    refresh = QtWidgets.QPushButton('刷新')
    if developer:
        for key, label in labels.items():
            status.addItem(label, key)
        version.setPlaceholderText('修复版本')
        for widget in (status, version, save):
            actions.addWidget(widget)
    actions.addStretch()
    actions.addWidget(refresh)
    executor = ThreadPoolExecutor(max_workers=1)
    timer = QtCore.QTimer(dialog)
    timer.setInterval(100)
    future = None
    rows = []

    def load(update=None):
        if update:
            feedback.set_review(*update, inbox)
        feedback.flush(feedback.local_outbox(), inbox)
        return feedback.inbox_rows(inbox, None if developer else username)

    def start(update=None):
        nonlocal future
        refresh.setEnabled(False)
        save.setEnabled(False)
        table.setEnabled(False)
        detail.setPlainText('正在读取反馈…')
        future = executor.submit(load, update)
        timer.start()

    def select():
        item = table.currentItem()
        if item is None:
            return
        record, review = rows[table.indexOfTopLevelItem(item)]
        calls = '\n'.join(json.dumps(call, ensure_ascii=False) for call in record.get('calls', []))
        detail.setPlainText('\n\n'.join((f"反馈编号：{record['reply_id']}\n会话：{record['session']}",
            '用户请求：\n' + record['request'], '回复：\n' + record['answer'],
            '调用记录：\n' + (calls or '无可用调用记录'), '组员备注：' + (record.get('note') or '无'))))
        status.setCurrentIndex(status.findData(review['status']))
        version.setText(review.get('version', ''))
        save.setEnabled(developer)

    def finish():
        nonlocal rows
        if not future.done():
            return
        timer.stop()
        table.clear()
        table.setEnabled(True)
        refresh.setEnabled(True)
        try:
            rows = future.result()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            detail.setPlainText(f'读取或保存失败：{exc}')
            return
        for record, review in rows:
            table.addTopLevelItem(QtWidgets.QTreeWidgetItem([record['updated'][:19].replace('T', ' '),
                '有用' if record['positive'] else '有问题', record.get('reason') or '', record['version'],
                labels[review['status']] + ' ' + review.get('version', '')]))
        if rows:
            table.setCurrentItem(table.topLevelItem(0))
        else:
            detail.setPlainText('暂无已同步反馈')

    def save_review():
        item = table.currentItem()
        if not developer or item is None:
            return
        if status.currentData() == 'fixed' and not version.text().strip():
            version.setFocus()
            QtWidgets.QMessageBox.information(dialog, '处理进展', '请填写修复版本。')
            return
        record, _ = rows[table.indexOfTopLevelItem(item)]
        start((record['reply_id'], status.currentData(), version.text().strip()))

    table.itemSelectionChanged.connect(select)
    refresh.clicked.connect(lambda: start())
    save.clicked.connect(save_review)
    timer.timeout.connect(finish)
    start()
    try:
        dialog.exec_()
    finally:
        timer.stop()
        executor.shutdown(wait=False)
        dialog.deleteLater()