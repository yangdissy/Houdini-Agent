"""No-process regression tests for Shell continuations."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import io
import os
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from houdini_agent.utils.mcp import client


def process(label="ok", code=0):
    def stream(text):
        return io.BytesIO(text.encode()) if sys.platform == "win32" else io.StringIO(text)

    return SimpleNamespace(stdout=stream((label + "\n") * 110), stderr=stream(""),
                           returncode=code, poll=lambda: code)


@pytest.fixture
def shell(monkeypatch, tmp_path):
    spawn = Mock(side_effect=lambda *a, **kw: process())
    monkeypatch.setattr("subprocess.Popen", spawn)
    monkeypatch.setattr(client.HoudiniMCP, "_tool_page_cache", OrderedDict())
    return client.HoudiniMCP(), spawn, dict(command="example", timeout=9, cwd=str(tmp_path))


def test_invalid_pages_and_cache_misses_never_execute(shell):
    mcp, spawn, args = shell
    for page in (False, True, None, -1, 0, 1.5, "1", "2", [], 2, 50000):
        result = mcp._tool_execute_shell(dict(args, page=page))
        assert not result["success"] and "未执行" in result["error"]
    spawn.assert_not_called()


def test_continuation_identity_failure_status_and_expiry(shell, monkeypatch):
    mcp, spawn, args = shell
    spawn.side_effect = lambda *a, **kw: process("failure", 7)
    assert not mcp._tool_execute_shell(args)["success"]
    continuation = dict(args, page=2)
    result = mcp._tool_execute_shell(continuation)
    assert not result["success"] and "failure" in result["result"]
    assert "退出码: 7" in mcp._tool_execute_shell(dict(args, page=3))["result"]
    assert "超出范围" in mcp._tool_execute_shell(dict(args, page=4))["error"]
    for changes in (dict(command="other"), dict(timeout=8), dict(cwd=os.path.dirname(args["cwd"]))):
        assert "未执行" in mcp._tool_execute_shell(dict(continuation, **changes))["error"]
    assert "未执行" in client.HoudiniMCP()._tool_execute_shell(continuation)["error"]
    mcp._username = "other"
    assert "未执行" in mcp._tool_execute_shell(continuation)["error"]
    mcp._username = None
    monkeypatch.setattr(mcp, "_check_shell_security", lambda _: "blocked")
    assert mcp._tool_execute_shell(continuation)["error"] == "blocked"
    monkeypatch.delattr(mcp, "_check_shell_security")
    monkeypatch.setattr(client.time, "monotonic", lambda: float("inf"))
    assert "page=1" in mcp._tool_execute_shell(continuation)["error"]
    assert spawn.call_count == 1


def test_dispatch_isolates_active_session_mode_and_disabled_tool(shell, monkeypatch):
    from houdini_agent.utils import tool_registry
    from tests.test_import_smoke import _install_qt_stubs
    _install_qt_stubs()
    from houdini_agent.core.tool_execution_mixin import ToolExecutionMixin

    registry = tool_registry.ToolRegistry()
    registry.register_core_tools([{"function": {"name": "execute_shell"}}])
    monkeypatch.setattr(tool_registry, "_instance", registry)
    mcp, spawn, args = shell
    tab = SimpleNamespace(mcp=mcp, _registry_execution_mode=lambda: "agent",
                          _agent_session_id="one", _session_id="other")

    def dispatch(**changes):
        return ToolExecutionMixin._execute_tool_in_bg(tab, "execute_shell", dict(args, **changes))

    assert dispatch()["success"]
    assert dispatch(page=2)["success"]
    tab._agent_session_id = None
    assert not dispatch(page=2, shell_session="one")["success"]
    tab._agent_session_id = "one"
    tab._registry_execution_mode = lambda: "plan_executing"
    assert not dispatch(page=2)["success"]
    tab._registry_execution_mode = lambda: "agent"
    registry.set_enabled("execute_shell", False)
    assert "禁用" in dispatch(page=2)["error"]
    assert spawn.call_count == 1


def test_new_invocation_invalidates_pending_and_failed_refresh(shell):
    mcp, spawn, args = shell
    entered, release = threading.Event(), threading.Event()

    def start(*a, **kw):
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
            return process("old")
        return process("new")

    spawn.side_effect = start
    with ThreadPoolExecutor(max_workers=4) as pool:
        old = pool.submit(mcp._tool_execute_shell, args)
        try:
            assert entered.wait(5)
            assert not mcp._tool_execute_shell(dict(args, page=2))["success"]
            assert mcp._tool_execute_shell(args)["success"]
        finally:
            release.set()
        assert "old" in old.result()["result"]
        reads = pool.map(mcp._tool_execute_shell, [dict(args, page=2)] * 16)
        assert all("new" in row["result"] for row in reads)
    assert spawn.call_count == 2
    spawn.side_effect = OSError("unavailable")
    assert not mcp._tool_execute_shell(args)["success"]
    assert "未执行" in mcp._tool_execute_shell(dict(args, page=2))["error"]
    assert spawn.call_count == 3
