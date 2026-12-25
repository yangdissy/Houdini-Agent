# -*- coding: utf-8 -*-
"""Input toolbar state synchronization tests."""

import unittest
from pathlib import Path

from tests.test_import_smoke import (
    _install_hou_stub,
    _install_qt_stubs,
    _install_thirdparty_stubs,
)

_install_hou_stub()
_install_thirdparty_stubs()
_install_qt_stubs()

from houdini_agent.ui.ai_tab import AITab


class _Style:
    def unpolish(self, _widget):
        pass

    def polish(self, _widget):
        pass


class _Widget:
    def __init__(self):
        self.text = ""
        self.tooltip = ""
        self.set_text_calls = 0
        self.set_tooltip_calls = 0
        self.visible = True
        self.properties = {}
        self._style = _Style()

    def itemData(self, index):
        return ('on', 'off', 'yolo')[index]

    def setText(self, text):
        self.set_text_calls += 1
        self.text = text

    def setToolTip(self, text):
        self.set_tooltip_calls += 1
        self.tooltip = text

    def setVisible(self, visible):
        self.visible = visible

    def setProperty(self, name, value):
        self.properties[name] = value

    def style(self):
        return self._style


class InputToolbarStateTest(unittest.TestCase):
    def _tab(self):
        tab = object.__new__(AITab)
        tab._agent_mode = False
        tab._plan_mode = False
        tab._confirm_mode = True
        tab._policy_failure_count = 0
        tab._policy_timeline_records = []
        tab._mode_guard_cache = {}
        tab.chk_confirm_mode = _Widget()
        tab.mode_guard_label = _Widget()
        tab.policy_timeline_btn = _Widget()
        tab.mode_combo = _Widget()
        tab.btn_send = _Widget()
        return tab

    def test_ask_hides_irrelevant_confirmation_and_shows_read_only(self):
        tab = self._tab()

        AITab._on_mode_changed(tab, 1)

        self.assertFalse(tab.chk_confirm_mode.visible)
        self.assertTrue(tab.mode_guard_label.visible)
        self.assertEqual(tab.mode_guard_label.text, "只读")
        self.assertEqual(tab.mode_guard_label.properties["risk"], "readonly")
        self.assertEqual(tab.policy_timeline_btn.text, "安全记录 0")

    def test_agent_confirmation_states_are_explicit(self):
        tab = self._tab()
        AITab._on_mode_changed(tab, 0)

        self.assertTrue(tab.chk_confirm_mode.visible)
        self.assertFalse(tab.mode_guard_label.visible)
        self.assertEqual(tab.mode_guard_label.text, "需确认")

        AITab._on_confirmation_changed(tab, 1)

        self.assertFalse(tab._confirm_mode)
        self.assertFalse(tab._yolo_mode)
        self.assertEqual(tab.chk_confirm_mode.properties["confirm"], "off")
        self.assertEqual(tab.mode_guard_label.text, "高风险")
        self.assertEqual(tab.mode_guard_label.properties["risk"], "high")

    def test_yolo_is_an_explicit_third_choice(self):
        tab = self._tab()
        AITab._on_mode_changed(tab, 2)
        AITab._on_confirmation_changed(tab, 2)
        self.assertTrue(tab._yolo_mode)
        self.assertFalse(tab._confirm_mode)
        self.assertIn("YOLO", tab.mode_guard_label.text)
        self.assertIn("覆盖", tab.chk_confirm_mode.tooltip)
        AITab._on_mode_changed(tab, 1)
        self.assertEqual(tab.mode_guard_label.text, "只读")
        AITab._on_confirmation_changed(tab, 0)
        self.assertFalse(tab._yolo_mode)
        self.assertTrue(tab._confirm_mode)

    def test_safety_entry_prioritizes_attention_count(self):
        tab = self._tab()
        tab._policy_timeline_records = [{"action": "allow"}] * 12
        tab._policy_failure_count = 2

        AITab._refresh_mode_guard_ui(tab)

        self.assertEqual(tab.policy_timeline_btn.text, "2 项需关注")
        self.assertTrue(tab.policy_timeline_btn.properties["failures"])
        self.assertIn("操作确认", tab.policy_timeline_btn.tooltip)

    def test_unchanged_token_stats_do_not_retrigger_button_updates(self):
        tab = self._tab()
        tab.token_stats_btn = _Widget()
        tab._token_stats = {
            "total_tokens": 1500,
            "estimated_cost": 0.02,
            "cache_read": 400,
            "cache_write": 100,
            "input_tokens": 1000,
            "output_tokens": 500,
            "reasoning_tokens": 0,
            "requests": 1,
        }

        AITab._update_token_stats_display(tab)
        AITab._update_token_stats_display(tab)

        self.assertEqual(tab.token_stats_btn.text, "Token 1.5K | $0.02")
        self.assertEqual(tab.token_stats_btn.set_text_calls, 1)
        self.assertEqual(tab.token_stats_btn.set_tooltip_calls, 1)

    def test_retry_removes_error_marker_and_reuses_last_user_message(self):
        tab = self._tab()
        tab._agent_session_id = None
        tab._conversation_history = [
            {"role": "user", "content": "build a sphere"},
            {"role": "assistant", "content": "[Error] rate limited"},
        ]
        starts = []
        tab._start_agent_run = lambda **kwargs: starts.append(kwargs)

        AITab._retry_last_request(tab)

        self.assertEqual(tab._conversation_history, [
            {"role": "user", "content": "build a sphere"},
        ])
        self.assertEqual(starts, [{"user_message": "build a sphere"}])

    def test_visual_review_menu_writes_only_its_user_and_reports_save_failure(self):
        from tempfile import TemporaryDirectory
        from unittest import mock
        from shared.user_paths import UserPaths
        from houdini_agent.utils.visual_review_settings import is_auto_visual_review_enabled

        with TemporaryDirectory() as root, mock.patch('shared.user_paths.get_repo_root', return_value=root):
            alice, bob = UserPaths('Alice'), UserPaths('Bob')
            for user in (alice, bob):
                user.user_root.mkdir(parents=True)
            tab = self._tab()
            tab._user_paths = alice
            menu = mock.Mock()
            action = menu.addAction.return_value
            tab._add_auto_visual_review_action(menu)
            action.setChecked.assert_called_once_with(True)
            save = action.triggered.connect.call_args.args[0]
            tab._user_paths = bob
            save(False)
            self.assertIs(is_auto_visual_review_enabled(alice), False)
            self.assertIs(is_auto_visual_review_enabled(bob), True)
            with mock.patch('houdini_agent.ui.header.set_auto_visual_review_enabled', side_effect=PermissionError), mock.patch(
                'houdini_agent.ui.header.QtWidgets.QMessageBox.warning'
            ) as warning:
                save(True)
                warning.assert_called_once()
                action.setChecked.assert_called_with(False)

    def test_context_menu_scope_and_export_location(self):
        root = Path(__file__).resolve().parents[1]
        input_area = (root / "houdini_agent/ui/input_area.py").read_text(encoding="utf-8")
        header = (root / "houdini_agent/ui/header.py").read_text(encoding="utf-8")
        rich_content = (root / "houdini_agent/ui/cursor_rich_content.py").read_text(encoding="utf-8")

        menu_body = input_area.split("def _show_attach_menu", 1)[1].split(
            "def _build_confirmation_selector", 1
        )[0]
        self.assertIn("context.attach_image", menu_body)
        self.assertIn("context.read_selection", menu_body)
        self.assertIn("context.read_network", menu_body)
        self.assertIn("context.auto_read", menu_body)
        self.assertNotIn("btn_export_train", menu_body)

        overflow_body = header.split("def _show_overflow_menu", 1)[1].split(
            "def _show_reply_feedback", 1
        )[0]
        self.assertIn("menu.addAction(tr('correction.menu_label'), self._slash_diagnostics)", overflow_body)
        self.assertNotIn("train.menu_label", overflow_body)
        self.assertNotIn("btn_export_train.click", overflow_body)
        self.assertNotIn("header.menu.update", overflow_body)
        self.assertNotIn("header.menu.switch_user", overflow_body)
        self.assertNotIn("_add_dev_feature_toggle_menu", overflow_body)
        self.assertNotIn('menu.addAction("Update", self.btn_update.click)', overflow_body)
        self.assertIn('is_qobject_alive(btn)', rich_content)
        self.assertNotIn(
            'QtCore.QTimer.singleShot(1500, lambda: btn.setText("复制"))',
            rich_content,
        )


if __name__ == "__main__":
    unittest.main()
