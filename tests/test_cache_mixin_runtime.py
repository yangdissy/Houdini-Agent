# -*- coding: utf-8 -*-
"""Minimal runtime coverage for cache loading."""

import json
import tempfile
import unittest
from pathlib import Path

from tests.test_import_smoke import _install_qt_stubs

_install_qt_stubs()

from houdini_agent.core.cache_mixin import CacheMixin


class _Tabs:
    def count(self):
        return 1

    def tabData(self, index):
        return "initial"

    def setTabData(self, index, value):
        self.session_id = value


class CacheMixinRuntimeTest(unittest.TestCase):
    def test_restore_interrupted_write_is_paused_and_review_only(self):
        from unittest.mock import Mock
        from houdini_agent.core.run_recovery import RunProgress
        from houdini_agent.core.send_orchestrator_mixin import SendOrchestratorMixin
        from houdini_agent.core.session_state import SessionState
        from houdini_agent.core.workspace_persistence import save_workspace, load_restore_plan
        from houdini_agent.core.cache_mixin import _restore_interruption

        history = [dict(role="user", content="create a box"),
                   dict(role="assistant", content=None, tool_calls=[dict(id="a", type="function",
                        function=dict(name="create_node", arguments="{}"))]),
                   dict(role="tool", tool_call_id="a", content="receipt"),
                   dict(role="assistant", content="[Error] 核验未完成")]
        for status in ("executed", "unknown"):
            progress = RunProgress(False, calls=1, results=1, write_status=status)
            state = SessionState("loaded", "now", history, interruption=progress.checkpoint())
            with tempfile.TemporaryDirectory() as tmp:
                self.assertTrue(save_workspace(Path(tmp), {"loaded": state}, [("loaded", "A")], "loaded"))
                record = load_restore_plan(Path(tmp)).sessions[0][2]
            self.assertEqual(record.conversation_history, history)
            tab = object.__new__(SendOrchestratorMixin)
            tab._session_id = "loaded"
            tab._sessions = {"loaded": {}, "blank": {}}
            tab._conversation_history = list(record.conversation_history)
            tab._fire_session_hook = tab._add_user_message = Mock()
            tab.client = Mock()
            tab._current_provider = Mock(return_value="offline")
            tab._start_agent_run = Mock()
            _restore_interruption(tab._sessions["loaded"], record.interruption)
            self.assertTrue(tab._sessions["loaded"]["writes_paused"])
            self.assertEqual(tab._sessions["loaded"]["recovery"].write_status, status)
            self.assertFalse(tab._sessions["blank"])
            tab._start_agent_run.assert_not_called()
            tab._retry_last_request()
            self.assertFalse(tab._start_agent_run.call_args.args[0]["use_agent"])
            self.assertEqual(tab._conversation_history[:-1], history)

    def test_load_cache_silent_uses_session_cache_record(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            cache_file = Path(temp_dir) / "session_loaded.json"
            cache_file.write_text(json.dumps({
                "version": "1.0",
                "session_id": "loaded",
                "created_at": "2026-08-17T12:00:00",
                "conversation_history": [{"role": "user", "content": "hello"}],
                "context_summary": "summary",
                "token_stats": {"total_tokens": 7},
            }), encoding="utf-8")

            tab = object.__new__(CacheMixin)
            tab._conversation_history = []
            tab._context_summary = ""
            tab._session_id = "initial"
            tab._session_created_at = ""
            tab._token_stats = {}
            tab._sessions = {"initial": {}}
            tab.session_tabs = _Tabs()
            tab.todo_list = None
            tab._render_conversation_history = lambda: None
            tab._update_token_stats_display = lambda: None
            tab._update_context_stats = lambda: None
            renamed = []
            tab._auto_rename_tab = renamed.append

            loaded = tab._load_cache(cache_file, silent=True)

        self.assertTrue(loaded)
        self.assertEqual(tab._session_id, "loaded")
        self.assertEqual(tab._conversation_history, [{"role": "user", "content": "hello"}])
        self.assertEqual(tab._context_summary, "summary")
        self.assertEqual(tab._token_stats, {"total_tokens": 7})
        self.assertEqual(tab._sessions["loaded"]["conversation_history"], tab._conversation_history)
        self.assertEqual(renamed, ["hello"])


if __name__ == "__main__":
    unittest.main()
