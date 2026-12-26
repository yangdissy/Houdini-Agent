"""Opt-in real Houdini UI test. Run from ordinary Python with a local houdini.exe."""
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
import traceback

ROOT = Path(__file__).resolve().parents[2]


def launch(exe):
    sys.path.insert(0, str(ROOT))
    from houdini_agent.utils.isolated_runner import IsolatedProcessRunner

    hfs = exe.parent.parent
    libraries = list((hfs / "houdini").glob("python3.*libs"))
    if exe.name.lower() != "houdini.exe" or not libraries or exe.drive.startswith("\\\\"):
        raise ValueError("Expected a local SideFX installation")
    work = Path(tempfile.mkdtemp(prefix="ha-gui-")).resolve()
    paths = IsolatedProcessRunner._create_layout(work)
    startup = work / "startup"
    for lib in libraries:
        folder = startup / lib.name
        folder.mkdir(parents=True)
        (folder / "uiready.py").write_text(
            "import runpy\nrunpy.run_path(%r, run_name='__gui__')\n" % str(Path(__file__).resolve()),
            encoding="utf-8",
        )
    search = [startup, hfs / "packages/apex", hfs / "packages/kinefx", hfs / "houdini"]
    env = IsolatedProcessRunner._build_environment(exe, ROOT, paths, {
        "HOUDINI_PATH": ";".join(p.as_posix() for p in search if p.is_dir()),
        "HOUDINI_PACKAGE_SKIP": "1", "HOUDINI_OTLSCAN_PATH": "@/otls",
        "HOUDINI_TOOLBAR_PATH": "$HOUDINI_USER_PREF_DIR/toolbar;$HFS/houdini/toolbar",
        "HOUDINI_DESK_PATH": "$HFS/houdini/desktop",
        "HOUDINI_MAXTHREADS": "2", "PYTHONNOUSERSITE": "1", "OPENBLAS_NUM_THREADS": "1",
        "HOUDINI_DISABLE_CONSOLE": "1", "HOUDINI_NO_START_PAGE_SPLASH": "1",
        "HOUDINI_NO_SPLASH": "1", "HOUDINI_ANONYMOUS_STATISTICS": "0",
    })
    with (work / "startup.log").open("wb") as log:
        child = subprocess.Popen([str(exe), "-foreground"], cwd=paths["artifacts"], env=env,
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        (work / "owner").write_text(str(child.pid))
        print(work, child.pid, flush=True)
        # Never kill a GUI or attach to an existing instance.
        code = child.wait(timeout=180)
    result = json.loads((work / "report.json").read_text(encoding="utf-8"))
    print(json.dumps({k: v for k, v in result.items() if k != "sources"}))
    return int(code != 0 or result["pid"] != child.pid or not result.get("passed"))


def scenario(report):
    import hou
    from houdini_agent.qt_compat import QtCore, QtWidgets
    from houdini_agent.core.houdini_main_thread_executor import HoudiniMainThreadExecutor
    from houdini_agent.core.runtime_state_mixin import RuntimeStateMixin
    from houdini_agent.core.tool_execution_mixin import ToolExecutionMixin
    from host_particle_flow import check_sources
    from houdini_scenarios import _runtime

    def main_thread():
        assert threading.current_thread() is threading.main_thread()
        assert QtCore.QThread.currentThread() == QtWidgets.QApplication.instance().thread()

    class Bridge(QtCore.QObject, ToolExecutionMixin, RuntimeStateMixin):
        requested = QtCore.Signal()
        _agent_mode, _plan_mode = True, False

        def emit_request(self, name, args):
            assert threading.current_thread() is not threading.main_thread()
            self._pending_tool_request_queue.put((name, args))
            self.requested.emit()

        @QtCore.Slot()
        def dispatch(self):
            try:
                main_thread()
                self._on_execute_tool_main_thread()
                report["main_thread_calls"] += 1
            except Exception:
                self._tool_result_queue.put({"success": False, "error": traceback.format_exc()})

    main_thread()
    assert hou.qt.mainWindow().isVisible()
    viewer = hou.ui.curDesktop().paneTabOfType(hou.paneTabType.SceneViewer)
    assert viewer and viewer.isCurrentTab()
    bridge = Bridge()
    bridge.mcp, _ = _runtime()
    bridge._pending_tool_request_queue = queue.Queue()
    bridge._tool_result_queue = queue.Queue()
    bridge.requested.connect(bridge.dispatch, QtCore.Qt.BlockingQueuedConnection)
    executor = bridge._houdini_main_thread_executor = HoudiniMainThreadExecutor(
        bridge.emit_request, None, bridge._tool_result_queue, main_timeout=10)
    report.update(main_thread_calls=0, sources=check_sources(), viewer=viewer.name(),
                  qt=QtCore.qVersion(), samples={}, undo={})

    def settle():
        for _ in range(8):
            yield

    def request(tool, node, expect=True, **kwargs):
        args = dict(kwargs, node_path=node.path())
        results = queue.Queue()
        worker = threading.Thread(target=lambda: results.put(executor.execute(tool, args)))
        worker.start()
        while worker.is_alive():
            yield
        reply = results.get_nowait()
        assert reply["success"] is expect, reply
        assert hou.updateModeSetting() == hou.updateMode.Manual
        yield from settle()
        return reply

    hou.setUpdateMode(hou.updateMode.Manual)
    hou.playbar.setUseIntegerFrames(False)
    hou.setFrame(7.5)
    obj = hou.node("/obj")
    assert not obj.children()
    parent = obj.createNode("geo", "bench")
    box = parent.createNode("box")
    target = parent.createNode("null")
    target.setInput(0, box)
    sibling = parent.createNode("box")
    sibling.setDisplayFlag(True)
    other = obj.createNode("geo", "unrelated")
    visible = other.createNode("python")
    hou.session.gui_probe = []
    visible.parm("python").set("hou.session.gui_probe.append(hou.updateModeSetting().name())")
    visible.setDisplayFlag(True)
    hidden = other.createNode("box")
    events = []

    def observe(**kwargs):
        events.append(kwargs["event_type"].name())

    visible.addEventCallback((hou.nodeEventType.InputDataChanged, hou.nodeEventType.FlagChanged,
                              hou.nodeEventType.ParmTupleChanged), observe)
    viewer.setPwd(obj)
    yield from settle()
    nodes = (sibling, visible, hidden)
    selected = hou.selectedNodes()

    def sample(stage):
        report["undo"][stage] = hou.undos.undoLabels()[:3]
        state = dict(cooks=[n.cookCount() for n in nodes], events=list(events), frame=hou.frame(),
                     callbacks=list(hou.session.gui_probe))
        report["samples"][stage] = state
        assert hou.frame() == 7.5 and hou.selectedNodes() == selected
        assert sibling.isDisplayFlagSet() and visible.isDisplayFlagSet()
        assert hou.updateModeSetting() == hou.updateMode.Manual
        return state

    initial = sample("before")
    assert all(n.needsToCook() for n in nodes)
    yield from request("set_node_parameter", box, param_name="scale", value=2)
    assert target.needsToCook() and box.cookCount() == target.cookCount() == 0
    sample("edit")
    yield from request("cook_node", target)
    assert not target.needsToCook() and tuple(target.geometry().boundingBox().sizevec()) == (2, 2, 2)
    sample("explicit")
    count = target.cookCount()
    yield from request("cook_node", target, force=True)
    assert target.cookCount() > count
    sample("force")
    broken = parent.createNode("attribwrangle")
    broken.setInput(0, box)
    broken.parm("snippet").set("@P.x = ;")
    sample("before_failure")
    yield from request("cook_node", broken, expect=False)
    assert broken.errors()
    sample("failed")
    yield from request("set_node_parameter", broken, param_name="snippet", value="@P.x += 3;")
    sample("repair")
    yield from request("cook_node", broken)
    assert not broken.errors() and broken.geometry().boundingBox().center()[0] == 3
    sample("recovered")
    report["undo_result"] = hou.undos.performUndo()
    yield from settle()
    report["after_undo"] = [broken.parm("snippet").eval(), box.parm("scale").eval()]
    sample("undo")
    assert report["main_thread_calls"] == 6 and not executor.is_blocked()
    with hou.RedrawBlock():
        try:
            hou.setUpdateMode(hou.updateMode.AutoUpdate)
            target.cook(force=True)
        finally:
            hou.setUpdateMode(hou.updateMode.Manual)
    yield from settle()
    sample("temporary_auto")
    unchanged = all(s == initial for s in report["samples"].values())

    # Positive control: persistent Auto should actually evaluate the displayed SOP.
    hou.setUpdateMode(hou.updateMode.AutoUpdate)
    yield from settle()
    hou.setUpdateMode(hou.updateMode.Manual)
    positive = sample("positive")
    assert len(positive["callbacks"]) > len(initial["callbacks"])
    assert positive["cooks"][0] > initial["cooks"][0] and positive["cooks"][2] == initial["cooks"][2]
    visible.parm("python").set("# Validate the event observer")
    yield from settle()
    report["observer_control"] = list(events)
    assert "ParmTupleChanged" in events
    assert unchanged
    assert report["undo"]["force"] == report["undo"]["explicit"] == report["undo"]["edit"]
    assert report["undo"]["failed"] == report["undo"]["before_failure"]
    assert report["undo"]["recovered"] == report["undo"]["repair"]
    assert report["undo_result"] and report["after_undo"] == ["@P.x = ;", 2]
    report["sources"] = check_sources()


def start():
    import hou

    work = Path(os.environ["HOUDINI_TEST_ROOT"]).resolve()
    if not hou.isUIAvailable() or (work / "owner").read_text() != str(os.getpid()):
        raise RuntimeError("Refusing to operate outside the spawned Houdini")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    report = dict(pid=os.getpid(), version=hou.applicationVersionString(), root=str(ROOT), ticks=0,
                  prefs=hou.getenv("HOUDINI_USER_PREF_DIR"), search=hou.houdiniPath())
    steps = scenario(report)
    deadline = time.monotonic() + 90
    busy = False

    def tick():
        nonlocal busy
        if busy:
            return
        busy = True
        try:
            assert __debug__ and time.monotonic() < deadline
            assert work in Path(hou.getenv("HOUDINI_USER_PREF_DIR")).resolve().parents
            report["ticks"] += 1
            next(steps)
            return
        except StopIteration:
            report["passed"] = True
        except Exception:
            report["error"] = traceback.format_exc()
        finally:
            busy = False
        hou.ui.removeEventLoopCallback(tick)
        (work / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        hou.exit(0 if report.get("passed") else 1, suppress_save_prompt=True)

    hou.ui.addEventLoopCallback(tick)


if __name__ == "__gui__":
    start()
elif __name__ == "__main__":
    sys.exit(launch(Path(sys.argv[1]).resolve(strict=True)))
