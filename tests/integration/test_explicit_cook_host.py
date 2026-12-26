"""Run only against the isolated synthetic scene created by this test."""
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]


def check_host():
    import hou

    scratch = Path(os.environ["HOUDINI_TEST_ROOT"]).resolve()
    if not __debug__ or hou.isUIAvailable() or Path.cwd().resolve() != scratch / "artifacts":
        raise RuntimeError("Expected isolated hython")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from houdini_scenarios import _runtime, _run
    from host_particle_flow import check_sources

    check_sources()
    client, executor = _runtime()
    hou.hipFile.clear(suppress_save_prompt=True)
    hou.setFrame(7.5)
    hou.setUpdateMode(hou.updateMode.Manual)
    parent = hou.node("/obj").createNode("geo")
    box = parent.createNode("box")
    target = parent.createNode("null")
    target.setInput(0, box)
    empty = parent.createNode("null")
    sibling = parent.createNode("box")
    sibling.setDisplayFlag(True)
    sibling.setSelected(True, clear_all_selected=True)
    unrelated = hou.node("/obj").createNode("geo").createNode("box")
    unrelated.setDisplayFlag(True)
    before = hou.selectedNodes(), sibling.cookCount(), unrelated.cookCount()

    def call(name, node, expect=True, **args):
        result = _run(executor, client, name, dict(args, node_path=node.path()))
        assert result["success"] is expect, result
        assert hou.updateModeSetting() == hou.updateMode.Manual and hou.frame() == 7.5
        assert (hou.selectedNodes(), sibling.cookCount(), unrelated.cookCount()) == before
        assert sibling.isDisplayFlagSet() and unrelated.isDisplayFlagSet()
        return result

    call("set_node_parameter", box, param_name="scale", value=2)
    assert target.needsToCook() and box.cookCount() == target.cookCount() == 0
    call("cook_node", target)
    assert not target.needsToCook() and tuple(target.geometry().boundingBox().sizevec()) == (2, 2, 2)
    count = target.cookCount()
    call("cook_node", target)
    assert target.cookCount() == count
    call("cook_node", target, force=True)
    assert target.cookCount() > count and not target.isBypassed()
    call("cook_node", empty)
    assert not empty.needsToCook() and empty.geometry().intrinsicValue("pointcount") == 0

    broken = parent.createNode("attribwrangle")
    broken.setInput(0, box)
    call("set_node_parameter", broken, param_name="snippet", value="@P.x = ;")
    call("cook_node", broken, expect=False)
    assert broken.errors()
    call("set_node_parameter", broken, param_name="snippet", value="@P.x += 3;")
    call("cook_node", broken)
    assert not broken.errors() and broken.geometry().boundingBox().center()[0] == 3

    def fail_once(args):
        parent.createNode("null", "partial")
        raise ValueError("original controlled failure")

    client._tool_set_node_parameter = fail_once
    try:
        failed = call("set_node_parameter", box, expect=False, param_name="scale", value=3)
    finally:
        del client._tool_set_node_parameter
    assert "original controlled failure" in failed["error"], failed
    assert parent.node("partial") and not executor.is_blocked()
    hou.undos.performUndo()
    assert parent.node("partial") is None and broken.parm("snippet").eval() == "@P.x += 3;"
    call("set_node_parameter", box, param_name="scale", value=4)
    assert target.needsToCook()
    call("cook_node", target)
    assert tuple(target.geometry().boundingBox().sizevec()) == (4, 4, 4)
    check_sources()
    print("EXPLICIT_COOK_OK")


if __name__ == "__main__":
    check_host()
else:
    import pytest
    from houdini_agent.utils.isolated_runner import IsolatedProcessRunner

    @pytest.mark.houdini_integration
    def test_explicit_cook_and_undo(hython_executable, tmp_path):
        result = IsolatedProcessRunner(tmp_path / "host", timeout=120).run(
            hython_executable, [str(Path(__file__).resolve())], repository_root=ROOT,
            extra_env={"HOUDINI_MAXTHREADS": "2", "PYTHONNOUSERSITE": "1",
                       "HOUDINI_PATH": "$HFS/houdini", "HOUDINI_PACKAGE_SKIP": "1",
                       "HOUDINI_OTLSCAN_PATH": "$HFS/houdini/otls"},
        )
        assert result.status == "passed" and "EXPLICIT_COOK_OK" in result.stdout, (
            result.artifact_dir, result.stderr, result.stdout[-1200:])
