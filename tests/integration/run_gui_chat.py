"""Offline MainWindow/AITab regression in a dedicated Windows Houdini process."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback

ROOT = Path(__file__).resolve().parents[2]
WRITES = {"write", "cancel", "closed", "deleted"}


def fingerprint(root, filenames):
    digest = hashlib.sha256()
    for name in sorted(filenames):
        digest.update(name.encode("utf-8") + b"\0")
        digest.update(hashlib.sha256((root / name).read_bytes()).digest())
    return digest.hexdigest()


def launch(exe):
    sys.path.insert(0, str(ROOT))
    from houdini_agent.utils.isolated_runner import IsolatedProcessRunner

    hfs = exe.parent.parent
    libraries = list((hfs / "houdini").glob("python3.*libs"))
    if exe.name.lower() != "houdini.exe" or not libraries or exe.drive.startswith("\\\\"):
        raise ValueError("Expected local houdini.exe")
    work = Path(tempfile.mkdtemp(prefix="ha-chat-")).resolve()
    paths = IsolatedProcessRunner._create_layout(work)
    # Mirror source only. Even __file__-relative cache/config paths are disposable.
    mirror = work / "source"
    child_script = mirror / "tests/integration" / Path(__file__).name
    child_script.parent.mkdir(parents=True)
    shutil.copyfile(__file__, child_script)
    (mirror / "README.md").touch()
    files = subprocess.check_output([
        "git", "ls-files", "-z", "--", "houdini_agent/*.py", "shared/*.py",
        "houdini_agent/ui/*.qss", "houdini_agent/prompts/*.txt",
        "houdini_agent/utils/mcp/node_inputs.json", "config/security_policy.json",
    ], cwd=ROOT).decode().strip("\0").split("\0")
    for name in files:
        src = ROOT / name
        if not src.is_file() or src.resolve() != src:
            raise ValueError("Unexpected source path")
        (mirror / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, mirror / name)
    digest = fingerprint(ROOT, files)
    if fingerprint(mirror, files) != digest:
        raise RuntimeError("Source changed while building test mirror")
    startup = work / "startup"
    for lib in libraries:
        folder = startup / lib.name
        folder.mkdir(parents=True)
        (folder / "uiready.py").write_text(
            "import runpy\nrunpy.run_path(%r, run_name='__gui__')\n" % str(child_script), encoding="utf-8")
    search = [startup, hfs / "packages/apex", hfs / "packages/kinefx", hfs / "houdini"]
    env = IsolatedProcessRunner._build_environment(exe, mirror, paths, {
        "HOUDINI_PATH": ";".join(p.as_posix() for p in search if p.is_dir()),
        "HOUDINI_PACKAGE_SKIP": "1", "HOUDINI_OTLSCAN_PATH": "@/otls",
        "HOUDINI_TOOLBAR_PATH": "$HOUDINI_USER_PREF_DIR/toolbar;$HFS/houdini/toolbar",
        "HOUDINI_DESK_PATH": "$HFS/houdini/desktop", "HOUDINI_MAXTHREADS": "2",
        "PYTHONNOUSERSITE": "1", "OPENBLAS_NUM_THREADS": "1", "HOUDINI_NO_SPLASH": "1",
        "HOUDINI_DISABLE_CONSOLE": "1", "HOUDINI_NO_START_PAGE_SPLASH": "1",
        "HOUDINI_ANONYMOUS_STATISTICS": "0",
        "HA_CHAT_DIGEST": digest,
    })
    with (work / "startup.log").open("wb") as log:
        proc = subprocess.Popen([str(exe), "-foreground"], cwd=paths["artifacts"], env=env,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        (work / "owner").write_text(str(proc.pid))
        print(work, proc.pid, flush=True)
        code = proc.wait(timeout=210)
    report = json.loads((work / "report.json").read_text(encoding="utf-8"))
    print(json.dumps(report, ensure_ascii=True)[:3000])
    return int(code != 0 or proc.pid != report["pid"] or not report.get("passed"))


def isolate(work, report):
    """Block Python network/process calls and keep application state in work."""
    from houdini_agent import qt_compat as compat
    qt = compat.QtCore
    report["blocked"] = []
    system = Path(os.environ["SystemRoot"])
    hfs = Path(os.environ["HFS"])
    readonly = {system, hfs, hfs.resolve()}

    def guard(event, args):
        forbidden = event in ("socket.connect", "socket.bind", "socket.getaddrinfo",
                              "socket.sendto", "subprocess.Popen", "os.system")
        if event in ("open", "os.mkdir", "os.remove", "os.rmdir", "os.rename", "sqlite3.connect"):
            for path in args[:2 if event == "os.rename" else 1]:
                if not isinstance(path, (bytes, str)):
                    continue
                actual = Path(os.path.abspath(os.fsdecode(path)))
                if work == actual or work in actual.parents:
                    continue
                if event == "open" and not args[2] & (os.O_RDWR | os.O_WRONLY | os.O_CREAT | os.O_TRUNC):
                    if readonly.intersection(actual.parents):
                        continue
                forbidden = True
        if forbidden:
            if len(report["blocked"]) < 10:
                report["blocked"].append(event)
            raise PermissionError("Offline chat test denied " + event)

    sys.addaudithook(guard)

    class LocalQt:
        def __getattr__(self, name):
            return getattr(qt, name)

        @staticmethod
        def QSettings(*args):
            return qt.QSettings(str(work / "synthetic.ini"), qt.QSettings.IniFormat)

    compat.QtCore = LocalQt()
    compat.QSettings = LocalQt.QSettings
    widgets = compat.QtWidgets
    from houdini_agent import main
    MainWindow = main.MainWindow
    from houdini_agent.ui.ai_tab import AITab, AIClient, HOUDINI_TOOLS
    from houdini_agent.utils import reply_feedback
    from houdini_agent.utils.tool_registry import get_tool_registry
    from houdini_agent.utils.visual_review_settings import set_auto_visual_review_enabled
    from shared.user_paths import UserPaths

    def skip(*args, **kwargs):
        pass

    for name in ("_load_workspace", "_save_workspace", "_prepare_user_memory_db", "_maybe_offer_migration"):
        setattr(MainWindow, name, skip)
    for name in ("_configure_external_mcp_adapter", "_init_memory_system", "_init_plugin_system",
                 "_load_custom_provider_config", "_refresh_stale_model_catalog",
                 "_maybe_generate_title", "_prepare_feedback", "_on_user_feedback",
                 "_run_conversation_retention_cleanup", "_run_diagnostics_retention_cleanup"):
        setattr(AITab, name, skip)
    reply_feedback.sync_background = skip
    registry = get_tool_registry()
    assert not registry.policy.error and (ROOT / "houdini_agent/ui/style_template.qss").is_file()
    if not registry.initialized:
        registry.register_core_tools(HOUDINI_TOOLS)

    def init(client, username):
        client._username = username
        client._api_keys = {}
        client._stop_event = threading.Event()
        client._streaming_tool_executor = None
        client._tool_executor = client._batch_tool_executor = None

    AIClient.__init__ = init
    AIClient.has_api_key = lambda *args: True
    AIClient.chat_stream = stream
    def fail_dialog(*args):
        report["errors"].append(str(args[2]))
        raise AssertionError(args[2])

    for kind in ("critical", "warning", "information", "question"):
        setattr(widgets.QMessageBox, kind, fail_dialog)
    (ROOT / "cache").mkdir(exist_ok=True)
    (ROOT / "cache/.access").write_text("offline_gui", encoding="utf-8")
    paths = UserPaths("offline_gui")
    assert ROOT in paths.user_root.parents
    paths.ensure_dirs()
    set_auto_visual_review_enabled(paths, False)
    return main


def stream(client, messages, **kwargs):
    """Synthetic transport only. Leave agent_loop_stream and tool policy intact."""
    assert threading.current_thread() is not threading.main_thread()
    turn = client.turn
    turn["thread"] = threading.current_thread()
    turn["round"] += 1
    assert turn["round"] <= 5
    case = turn["case"]

    def call(name, args):
        assert name in exposed, exposed
        yield dict(type="tool_call", tool_call=dict(
            id="call_" + case + "_" + name, type="function",
            function=dict(name=name, arguments=json.dumps(args))))
        yield dict(type="done", finish_reason="tool_calls")

    if not turn["entered"].is_set():
        assert any(turn["text"] in str(m["content"]) for m in messages if m.get("role") == "user")
        exposed = {t["function"]["name"] for t in kwargs["tools"]}
        if case in WRITES and "create_node" not in exposed:
            assert turn["round"] == 1, messages[-1]
            yield from call("search_tool_contracts", dict(query="create_node", load=True, limit=1))
            return
        turn["entered"].set()
        if not turn["release"].wait(12):
            raise TimeoutError("Synthetic stream was not released")
        if case == "error":
            raise RuntimeError("offline transport fault")
        if case in WRITES:
            yield from call("create_node", dict(parent_path="/obj/gui_fixture", node_type="box", node_name=case))
            return
    for message in messages:
        if case == "write" and message.get("tool_call_id") == "call_write_create_node" and not turn["received"]:
            turn["received"] = True
            turn["evidence"]["tool_reply"] = str(message.get("content"))[:350]
    yield dict(type="content", content="离线回复")
    yield dict(type="content", content="已完成")
    yield dict(type="done", finish_reason="stop")


def scenario(work, report):
    import hou
    for _ in range(15):
        yield
    main = isolate(work, report)
    report["source"] = str(Path(main.__file__).resolve())
    assert Path(report["source"]) == ROOT / "houdini_agent/main.py"
    from houdini_agent.qt_compat import QtCore, QtGui, QtWidgets, is_qobject_alive

    assert hou.qt.mainWindow().isVisible() and not hou.node("/obj").children()
    fixture = hou.node("/obj").createNode("geo", "gui_fixture")
    report.update(turns={}, main_calls=[], errors=[], qt=QtCore.qVersion())
    baseline = set(threading.enumerate())

    def record(typ, exc, tb):
        if len(report["errors"]) < 10:
            report["errors"].append("".join(traceback.format_exception(typ, exc, tb))[-600:])

    sys.excepthook = record
    threading.excepthook = lambda info: record(info.exc_type, info.exc_value, info.exc_traceback)

    def idle(n=5):
        for _ in range(n):
            yield

    def open_panel():
        window = main.show_tool(username="offline_gui")
        tab = window.ai_tab
        assert tab.styleSheet() and tab.mode_guard_label.property("risk") == "readonly"
        assert work in tab._user_paths.user_root.parents
        tab._auto_save_cache = False
        tab._auto_save_timer.stop()
        tab.web_check.setChecked(False)
        tab.read_combo.setCurrentIndex(0)
        tab.mode_combo.setCurrentIndex(0)
        tab.chk_confirm_mode.setCurrentIndex(1)
        assert tab.mode_guard_label.property("risk") == "high"
        actual = tab.mcp.execute_tool

        def checked(name, args, **options):
            assert threading.current_thread() is threading.main_thread()
            assert QtCore.QThread.currentThread() == QtWidgets.QApplication.instance().thread()
            report["main_calls"].append(name)
            assert name == "create_node" and args["parent_path"] == fixture.path()
            assert args["node_name"] == "write" and args["node_type"] == "box"
            return actual(name, args, **options)

        tab.mcp.execute_tool = checked
        return window

    def send(window, case):
        tab = window.ai_tab
        task = "请创建一个盒子节点" if case in WRITES else "请用中文说明测试结果"
        # A trailing "cancel" withdraws the task before the Stop button can be tested.
        text = f"{task}，离线测试 {len(report['turns']) + 1}"
        turn = tab.client.turn = dict(case=case, text=text, round=0, received=False, evidence=report,
                                      entered=threading.Event(), release=threading.Event())
        event = QtGui.QInputMethodEvent()
        event.setCommitString(text)
        QtWidgets.QApplication.sendEvent(tab.input_edit, event)
        assert tab.input_edit.toPlainText() == text
        mode = hou.updateModeSetting()
        tab.btn_send.click()
        assert tab._is_running and not tab.input_edit.toPlainText()
        while tab._is_running and not turn["entered"].is_set():
            yield
        assert turn["entered"].is_set(), tab._conversation_history[-1]
        response = tab._agent_response
        start = time.monotonic()
        yield from idle()
        elapsed = time.monotonic() - start
        assert elapsed < 5, elapsed
        assert tab._is_running and turn["thread"].is_alive()
        if case == "cancel":
            tab.btn_stop.click()
            assert tab.client.is_stop_requested()
        if case in ("closed", "deleted"):
            history = list(tab._conversation_history)
            window.close()
            assert not window.isVisible() and tab._houdini_main_thread_executor.is_shutdown()
            report[case + "_stopped"] = tab.client.is_stop_requested()
            if case == "deleted":
                replacement = open_panel()
                yield from idle()
                assert not is_qobject_alive(tab)
        turn["release"].set()
        while turn["thread"].is_alive() or (case != "deleted" and tab._is_running):
            yield
        yield from idle()
        assert hou.updateModeSetting() == mode
        assert [n.name() for n in fixture.children()] == ["write"]
        result = report["turns"][case] = dict(rounds=turn["round"], received=turn["received"],
                                              five_ticks_ms=round(elapsed * 1000))
        if case in ("closed", "deleted"):
            result["unchanged"] = tab._conversation_history == history
            if case == "deleted":
                assert not replacement.ai_tab._conversation_history
                return replacement
            return
        last = tab._conversation_history[-1]
        assert last["role"] == "assistant"
        reply = str(last.get("content"))
        result["response"] = reply[:160]
        assert tab.btn_send.isEnabled() and not tab.btn_stop.isVisible()
        if case == "error":
            assert "offline transport fault" in reply
        elif case == "cancel":
            assert "Stopped" in reply
        else:
            assert "离线回复已完成" in reply
            assert "离线回复已完成" in response._content
        if case == "write":
            cards = [item for item in response.execution_section._tool_calls if item.tool_name == "create_node"]
            assert len(cards) == 1 and cards[0]._success and cards[0]._result
            assert "/obj/gui_fixture/write" in report["tool_reply"]

    window = open_panel()
    yield from idle()
    assert window.ai_tab.isVisible()
    yield from send(window, "write")
    receipts = window.ai_tab._houdini_main_thread_executor.list_operation_receipts()
    report["receipts"] = [(r["tool_name"], r["state"]) for r in receipts]
    assert report["turns"]["write"]["received"]
    assert any(r["tool_name"] == "create_node" and r["success"] and r["result_available"]
               and r["session_id"] == window.ai_tab._session_id for r in receipts)
    for case in ("cancel", "error", "recover", "closed"):
        yield from send(window, case)
    window = open_panel()
    yield from idle()
    assert window.ai_tab.isVisible() and not window.ai_tab._conversation_history
    yield from send(window, "reopen2")
    window = yield from send(window, "deleted")
    yield from send(window, "reopen3")
    window.close()
    assert window.ai_tab._houdini_main_thread_executor.is_shutdown()
    yield from idle(25)
    report["threads_left"] = [t.name for t in threading.enumerate() if t not in baseline]
    for name, module in list(sys.modules.items()):
        if name.partition(".")[0] in ("houdini_agent", "shared") and getattr(module, "__file__", None):
            assert ROOT in Path(module.__file__).resolve().parents, name
    assert report["main_calls"] == ["create_node"]
    for case in ("closed", "deleted"):
        assert report[case + "_stopped"] and report["turns"][case]["unchanged"]
    assert not report["threads_left"] and not report["errors"] and not report["blocked"]


def start():
    import hou
    work = Path(os.environ["HOUDINI_TEST_ROOT"]).resolve()
    if not __debug__ or not hou.isUIAvailable() or (work / "owner").read_text() != str(os.getpid()):
        raise RuntimeError("Wrong host process")
    report = dict(pid=os.getpid(), version=hou.applicationVersionString(), ticks=0,
                  sha256=os.environ["HA_CHAT_DIGEST"])
    steps = scenario(work, report)
    deadline = time.monotonic() + 90
    busy = False

    def tick():
        nonlocal busy
        if busy:
            return
        busy = True
        try:
            assert ROOT == work / "source" and work in Path(hou.getenv("HOUDINI_USER_PREF_DIR")).parents
            assert time.monotonic() < deadline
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
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", type=Path)
    args = parser.parse_args()
    sys.exit(launch(args.exe.resolve(strict=True)))
