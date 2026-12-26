"""Manual cook and undo error boundaries. No live Houdini required."""
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.test_import_smoke import _install_thirdparty_stubs

_install_thirdparty_stubs()
from houdini_agent.utils.mcp import client
from houdini_agent.utils import tool_registry


@pytest.fixture
def host(monkeypatch):
    mode = SimpleNamespace(Manual="manual", OnMouseUp="mouse", AutoUpdate="auto")
    node = Mock()
    node.path.return_value = "/obj/OUT"
    node.errors.return_value = node.warnings.return_value = node.messages.return_value = ()
    node.needsToCook.return_value = True
    node.cookCount.return_value = 1
    events = []

    @contextmanager
    def block():
        events.append("block")
        try:
            yield
        finally:
            events.append("release")

    def set_mode(value):
        events.append(value)
        hou.mode = value

    def cook(force):
        events.append("cook")
        node.needsToCook.return_value = False
        node.cookCount.return_value += 1

    node.cook.side_effect = cook
    hou = SimpleNamespace(node=lambda path: node, mode=mode.Manual, updateMode=mode,
                          setUpdateMode=set_mode, updateModeSetting=lambda: hou.mode,
                          isUIAvailable=lambda: True, RedrawBlock=block, undos=SimpleNamespace(disabler=nullcontext))
    monkeypatch.setattr(client, "hou", hou)
    return client.HoudiniMCP(), hou, node, events


@pytest.mark.parametrize("mode", ["manual", "mouse", "auto"])
def test_explicit_cook_only_opens_dirty_manual_target(host, mode):
    mcp, hou, node, events = host
    hou.mode = mode
    assert mcp.cook_node(node.path())[0]
    assert hou.mode == mode
    assert events == (["block", "mouse", "cook", "manual", "release"] if mode == "manual" else ["cook"])
    events.clear()
    assert mcp.cook_node(node.path())[0]
    assert "mouse" not in events
    node.geometry.assert_not_called()


@pytest.mark.parametrize("failure", ["dirty", "unknown", "errors", "exception", "force_skipped"])
def test_no_false_success_or_implicit_retry(host, failure):
    mcp, hou, node, events = host
    node.cook.side_effect = None
    if failure == "unknown":
        node.needsToCook.return_value = None
    elif failure == "errors":
        node.errors.return_value = ("bad SOP",)
        node.needsToCook.return_value = False
    elif failure == "exception":
        node.cook.side_effect = RuntimeError("target failed")
    elif failure == "force_skipped":
        node.needsToCook.return_value = False
    report = mcp._tool_cook_node(dict(node_path=node.path(), force=failure == "force_skipped"))
    assert not report["success"] and report["error"]
    assert hou.mode == "manual" and node.cook.call_count <= 1
    if failure == "exception":
        assert "target failed" in report["error"] and events[-2:] == ["manual", "release"]


@pytest.mark.parametrize("ignored", ["mouse", "manual"])
def test_mode_mismatch_is_failure(host, ignored):
    mcp, hou, node, events = host
    setter = hou.setUpdateMode
    hou.setUpdateMode = lambda mode: setter(mode) if mode != ignored else None
    ok, data = mcp.cook_node(node.path())
    assert not ok and data["error"]
    assert node.cook.call_count == int(ignored == "manual")
    if ignored == "manual":
        assert "恢复" in data["error"]


def test_headless_restore_recovers_without_recooking(host):
    mcp, hou, node, events = host
    hou.isUIAvailable = lambda: False
    setter = hou.setUpdateMode

    def transient(mode):
        if mode == "manual" and "failed" not in events:
            events.append("failed")
            raise RuntimeError("transient")
        setter(mode)

    hou.setUpdateMode = transient
    assert mcp.cook_node(node.path())[0]
    assert events == ["auto", "cook", "failed", "manual"]
    assert hou.mode == "manual"


@pytest.mark.parametrize("fails", [False, True])
def test_gui_undo_disabled_only_during_mode_switches(host, fails):
    mcp, hou, node, events = host

    @contextmanager
    def disable():
        events.append("off")
        try:
            yield
        finally:
            events.append("on")

    hou.undos.disabler = disable
    if fails:
        node.cook.side_effect = RuntimeError("bad SOP")
    ok, _ = mcp.cook_node(node.path())
    assert ok is not fails
    expected = ["block", "off", "mouse", "on"]
    if not fails:
        expected.append("cook")
    assert events == expected + ["off", "manual", "on", "release"]


@pytest.mark.parametrize("failure", ["enter", "body", "exit", "both"])
def test_undo_only_falls_back_during_entry(host, monkeypatch, failure):
    mcp, hou, _, events = host
    registry = Mock()
    registry.get_execution_semantics.return_value = {"undo": True}
    monkeypatch.setattr(tool_registry, "get_tool_registry", lambda: registry)
    original = ValueError("original failure")

    @contextmanager
    def group(label):
        if failure == "enter":
            raise RuntimeError("unavailable")
        try:
            yield
        finally:
            events.append("exit")
            if failure in ("exit", "both"):
                raise RuntimeError("exit failed")

    hou.undos.group = group

    def run():
        with mcp._undo_group("create_node"):
            events.append("body")
            if failure in ("body", "both"):
                raise original

    if failure == "enter":
        run()
        assert events == ["body"]
        return
    if failure == "exit":
        with pytest.raises(RuntimeError, match="exit failed"):
            run()
    else:
        with pytest.raises(ValueError) as caught:
            run()
        assert caught.value is original
        if failure == "both":
            assert "exit failed" in str(original.__cause__)
    assert events == ["body", "exit"]
