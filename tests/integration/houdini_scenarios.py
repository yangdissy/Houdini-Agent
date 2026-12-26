from __future__ import print_function

import argparse
import json
import os
from pathlib import Path
import sys
import traceback

import hou

from houdini_agent.core.houdini_main_thread_executor import HoudiniMainThreadExecutor
from houdini_agent.utils.ai_client import HOUDINI_TOOLS
from houdini_agent.utils.mcp.client import HoudiniMCP
from houdini_agent.utils.tool_registry import get_tool_registry


def _write_result(path, scenario, status, checks=None, error=""):
    payload = {
        "schema_version": 1,
        "scenario": scenario,
        "status": status,
        "houdini_version": hou.applicationVersionString(),
        "python_version": sys.version.split()[0],
        "scene_path": hou.hipFile.path(),
        "checks": checks or {},
    }
    if error:
        payload["error"] = error
    Path(path).write_text(
        json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def _runtime():
    registry = get_tool_registry()
    if not registry.initialized:
        registry.register_core_tools(HOUDINI_TOOLS)
    client = object.__new__(HoudiniMCP)
    executor = HoudiniMainThreadExecutor(
        emit_tool_request=lambda name, kwargs: None,
        emit_batch_request=lambda batch: None,
        result_queue=None,
    )
    return client, executor


def _run(executor, client, tool_name, args):
    return executor.run_in_main_thread(
        tool_name=tool_name,
        kwargs=args,
        execute_tool=lambda name, kwargs: client.execute_tool(name, kwargs),
        cook_before_read=lambda: None,
        snapshot_network_children=lambda: {},
        diff_network_children=lambda before, after: None,
        refresh_selection_baseline=lambda: None,
        self_tracking_tools=frozenset(),
        error_formatter=str,
    )


def mutation_undo(test_root):
    client, executor = _runtime()
    project = hou.node("/obj").createNode("geo", "isolated_mutation")
    create = _run(executor, client, "create_node", {
        "node_type": "box",
        "node_name": "box1",
        "parent_path": project.path(),
    })
    if not create.get("success"):
        raise AssertionError("create_node failed: %r" % create)
    box_path = create.get("verification", {}).get("node_path")
    if not box_path or hou.node(box_path) is None:
        raise AssertionError("created node was not found")
    set_parm = _run(executor, client, "set_node_parameter", {
        "node_path": box_path,
        "param_name": "scale",
        "value": 2.0,
    })
    if not set_parm.get("success") or hou.node(box_path).parm("scale").eval() != 2.0:
        raise AssertionError("set_node_parameter failed: %r" % set_parm)
    null = project.createNode("null", "OUT")
    connect = _run(executor, client, "connect_nodes", {
        "from_path": box_path,
        "to_path": null.path(),
        "input_index": 0,
        "output_index": 0,
    })
    if not connect.get("success") or null.input(0) != hou.node(box_path):
        raise AssertionError("connect_nodes failed: %r" % connect)
    hou.undos.performUndo()
    if null.input(0) is not None:
        raise AssertionError("one undo did not restore the connection")
    return {
        "create": True,
        "set_parameter": True,
        "connect": True,
        "undo": True,
    }


def update_mode_restore(test_root):
    client, executor = _runtime()
    project = hou.node("/obj").createNode("geo", "isolated_update_mode")
    first_node = project.createNode("box", "manual_guard")
    hou.setUpdateMode(hou.updateMode.AutoUpdate)
    first = _run(executor, client, "set_node_parameter", {
        "node_path": first_node.path(), "param_name": "scale", "value": 2.0,
    })
    if not first.get("success") or hou.updateModeSetting() != hou.updateMode.Manual:
        raise AssertionError("default mutation guard did not enter Manual")
    hou.setUpdateMode(hou.updateMode.AutoUpdate)
    executor.set_explicit_update_mode("auto")
    second = _run(executor, client, "set_node_parameter", {
        "node_path": first_node.path(), "param_name": "scale", "value": 3.0,
    })
    if not second.get("success") or hou.updateModeSetting() != hou.updateMode.AutoUpdate:
        raise AssertionError("explicit Auto intent was not preserved")
    return {"default_manual": True, "explicit_auto": True}


def scene_write_safety(test_root):
    from houdini_agent.core.streaming_tool_executor import StreamingToolExecutor
    from houdini_agent.utils.undo_guard import restore_parameter, undo_created

    client, executor = _runtime()
    geo = hou.node('/obj').createNode('geo', 'write_safety')
    a, b, c = [geo.createNode('box') for _ in range(3)]
    b.parm('sizex').set(a.parm('sizex'))
    c.parm('sizex').set(a.parm('sizex'))
    def dispatch(name, args):
        return _run(executor, client, name, args)

    for name, value in [('sizex', 2), ('size', [2, 3, 4])]:
        result = dispatch('set_node_parameter', dict(node_path=b.path(), param_name=name, value=value))
        assert not result['success'] and a.parm('sizex').path() in result['error'], result
    other = geo.createNode('box')
    batch = dispatch('batch_set_parameters', dict(node_paths=[b.path(), other.path()], param_name='sizex', value=4))
    assert batch['partial'] and other.parm('sizex').eval() == 4, batch
    assert all(n.parm('sizex').eval() == 1 for n in (a, b, c))
    assert b.parm('sizex').getReferencedParm() == a.parm('sizex')
    assert restore_parameter(other, batch['_undo_snapshot']['parameters'][0])
    assert other.parm('sizex').eval() == 1

    subnet = geo.createNode('subnet')
    stream = StreamingToolExecutor(dispatch, None, None,
                                   runtime_profile_provider=get_tool_registry().build_streaming_executor_profile)
    read = ('r', 'get_network_structure', {'network_path': subnet.path()}, {})
    write = ('w', 'create_nodes_batch', dict(parent_path=subnet.path(),
             nodes=[dict(id='box', type='box', parameters={'size': [1, 2]})]), {})
    stream.execute_round([read])
    result = stream.execute_round([write, read])
    partial, after = result['results_ordered']
    assert partial['partial'] and not partial['success'] and not partial['replay_safe'], partial
    assert not result['dedup_flags'][1] and len(subnet.children()) == 1 and after['success'], result
    assert subnet.children()[0].name() in after['result'], after
    assert undo_created(hou, partial['verification']['created_paths'], partial['_undo_snapshot'])
    assert not subnet.children()

    built = dispatch('create_nodes_batch', dict(parent_path=subnet.path(),
        nodes=[dict(id=x, type='null', name=x) for x in ('src', 'alt', 'out')],
        connections=[{'from': 'src', 'to': 'out'}]))
    assert built['success'], built
    snap = built['_undo_snapshot']
    paths = [entry['path'] for entry in snap['created_nodes']]
    src, alt, out = [hou.node(p) for p in paths]
    out.setInput(0, alt)
    assert not undo_created(hou, paths, snap) and len(subnet.children()) == 3
    out.setInput(0, src)
    out.bypass(True)
    assert not undo_created(hou, paths, snap) and len(subnet.children()) == 3
    out.bypass(False)
    assert undo_created(hou, paths, snap) and not subnet.children()
    return {'reference_preserved': True, 'cache_refreshed': True, 'undo_verified': True}


def iterative_scene_edits(test_root):
    client, executor = _runtime()
    project = hou.node('/obj').createNode('geo', 'iterative_edits')
    box = project.createNode('box')
    output = project.createNode('null', 'OUT')
    output.setInput(0, box)
    output.setDisplayFlag(True)
    box.addSpareParmTuple(hou.RampParmTemplate('profile', 'Profile', hou.rampParmType.Float))
    ramp = box.parm('profile')
    ramp.set(hou.Ramp((hou.rampBasis.Linear,) * 2, (0.0, 1.0), (0.0, 1.0)))
    hou.setUpdateMode(hou.updateMode.Manual)
    original_frame = hou.frame()

    def apply(tool, **args):
        result = _run(executor, client, tool, dict(args, node_path=box.path()))
        assert result.get('success'), result
        assert hou.updateModeSetting() == hou.updateMode.Manual
        assert hou.frame() == original_frame and output.input(0) == box and output.isDisplayFlagSet()
        return result

    apply('set_node_parameter', param_name='scale', value=2.0)
    assert box.parm('scale').eval() == 2.0
    validation = apply('temporary_auto_validate_geometry')
    assert validation['health'] == 'healthy' and validation['restore_succeeded']

    for value in (0.5, 0.75):
        apply('set_node_parameter', param_name='profile2value', value=value)
        assert ramp.eval().values() == (0.0, value)
        inspection = apply('inspect_node')['data']
        assert inspection['parameters']['profile2value']['value'] == value

    box.parm('scale').setExpression('unknown_function()', hou.exprLanguage.Hscript)
    try:
        assert box.parm('scale').eval() != 3.0
    except hou.Error:
        pass
    apply('set_parameter_expression', param_name='scale', expression='1 + 2')
    assert box.parm('scale').eval() == 3.0
    validation = apply('temporary_auto_validate_geometry')
    assert validation['health'] == 'healthy' and not box.errors()
    return {'target': box.path(), 'frame': original_frame, 'ramp_iterations': 2,
            'manual_restored': True, 'expression_repaired': True}


def hip_save_reload(test_root):
    client, executor = _runtime()
    project = hou.node("/obj").createNode("geo", "isolated_saved_geo")
    box = project.createNode("box", "saved_box")
    box.parm("scale").set(3.0)
    hip_path = (Path(test_root) / "hip" / "isolated_save.hip").resolve()
    result = _run(executor, client, "save_hip", {"file_path": str(hip_path)})
    if not result.get("success") or not hip_path.is_file():
        raise AssertionError("save_hip failed: %r" % result)
    hou.hipFile.clear(suppress_save_prompt=True)
    hou.hipFile.load(str(hip_path), suppress_save_prompt=True)
    loaded = hou.node("/obj/isolated_saved_geo/saved_box")
    if loaded is None or loaded.parm("scale").eval() != 3.0:
        raise AssertionError("saved HIP did not restore the test fixture")
    return {"saved": True, "reloaded": True, "path_in_test_root": True}


def schema_handler_contract(test_root):
    client, executor = _runtime()
    registry = get_tool_registry()
    schemas = {
        item["function"]["name"]: item
        for item in HOUDINI_TOOLS
        if isinstance(item, dict) and isinstance(item.get("function"), dict)
    }
    names = (
        "create_node", "set_node_parameter", "connect_nodes",
        "save_hip", "undo_redo", "set_update_mode",
    )
    for name in names:
        if name not in schemas:
            raise AssertionError("missing schema: %s" % name)
        handler_name = HoudiniMCP._TOOL_DISPATCH.get(name)
        if not handler_name or not callable(getattr(HoudiniMCP, handler_name, None)):
            raise AssertionError("missing dispatch handler: %s" % name)
        meta = registry.get_meta(name)
        if meta is None or meta.runtime != "houdini":
            raise AssertionError("invalid registry metadata: %s" % name)
    project = hou.node("/obj").createNode("geo", "isolated_contract")
    result = _run(executor, client, "create_node", {
        "node_type": "null", "node_name": "dispatch_proof", "parent_path": project.path(),
    })
    if not result.get("success") or hou.node(project.path() + "/dispatch_proof") is None:
        raise AssertionError("formal execute_tool dispatch failed: %r" % result)
    return {"schema_count": len(names), "dispatch_execution": True}


def failure_recovery(test_root):
    client, executor = _runtime()
    project = hou.node("/obj").createNode("geo", "isolated_failure")
    original = HoudiniMCP._TOOL_DISPATCH["create_node"]

    def failing_handler(self, args):
        project.createNode("null", "partial_change")
        raise RuntimeError("controlled integration failure")

    setattr(HoudiniMCP, "_tool_controlled_failure", failing_handler)
    HoudiniMCP._TOOL_DISPATCH["create_node"] = "_tool_controlled_failure"
    try:
        failed = _run(executor, client, "create_node", {
            "node_type": "null", "node_name": "ignored", "parent_path": project.path(),
        })
    finally:
        HoudiniMCP._TOOL_DISPATCH["create_node"] = original
        delattr(HoudiniMCP, "_tool_controlled_failure")
    if failed.get("success"):
        raise AssertionError("controlled handler failure reported success")
    if executor.is_blocked():
        raise AssertionError("ordinary handler exception blocked the executor")
    hou.undos.performUndo()
    if project.node("partial_change") is not None:
        raise AssertionError("undo did not remove the partial change")
    recovered = _run(executor, client, "create_node", {
        "node_type": "null", "node_name": "after_failure", "parent_path": project.path(),
    })
    if not recovered.get("success") or project.node("after_failure") is None:
        raise AssertionError("executor did not recover after handler failure: %r" % recovered)
    return {"failure_reported": True, "undo_recovered": True, "next_call_succeeded": True}


def package_hda_isolation(test_root):
    package_marker = os.environ.get("HOUDINI_TEST_PACKAGE_MARKER")
    if package_marker != "isolated-package-loaded":
        raise AssertionError("temporary Houdini package was not loaded")
    hda_path = (Path(test_root) / "artifacts" / "isolated_asset.hda").resolve()
    subnet = hou.node("/obj").createNode("subnet", "isolated_asset_source")
    asset = subnet.createDigitalAsset(
        name="houdini_agent_test::isolated_asset::1.0",
        hda_file_name=str(hda_path),
        description="Houdini Agent Isolated Test Asset",
    )
    if not hda_path.is_file() or not hou.hda.definitionsInFile(str(hda_path)):
        raise AssertionError("temporary HDA was not created")
    asset.destroy()
    hou.hda.uninstallFile(str(hda_path))
    hou.hda.installFile(str(hda_path))
    definitions = hou.hda.definitionsInFile(str(hda_path))
    if not definitions:
        raise AssertionError("temporary HDA could not be reinstalled")
    instance = hou.node("/obj").createNode(definitions[0].nodeTypeName(), "isolated_asset_instance")
    if instance is None:
        raise AssertionError("temporary HDA instance was not created")
    instance.destroy()
    hou.hda.uninstallFile(str(hda_path))
    return {"package_loaded": True, "hda_lifecycle": True, "path_in_test_root": True}


def task_acceptance(test_root):
    from types import SimpleNamespace
    from houdini_agent.core.run_recovery import RunProgress
    from houdini_agent.core.task_evidence import TaskEvidence, record_host_result

    client, executor = _runtime()
    geo = hou.node('/obj').createNode('geo', 'acceptance_test')
    box = geo.createNode('box')
    hou.setFrame(12)
    tab = SimpleNamespace(_run_progress=RunProgress(False))
    checks = [dict(node_path=box.path(), frame=12, metric='point_count', expected=8),
              dict(node_path=box.path(), frame=12, metric='parameter', param_name='scale', expected=2)]
    evidence = tab._run_progress.evidence = TaskEvidence(checks)

    def run(name, **kwargs):
        args = dict(node_path=box.path(), **kwargs)
        result = _run(executor, client, name, args)
        assert result.get('success'), result.get('error')
        record_host_result(tab, name, args, result)
        return result

    hou.setUpdateMode(hou.updateMode.Manual)
    run('temporary_auto_validate_geometry')
    assert hou.updateModeSetting() == hou.updateMode.Manual
    assert evidence.report()['checks'][0]['status'] == 'passed', evidence.report()
    run('set_node_parameter', param_name='scale', value=2)
    assert not evidence.samples
    run('get_parameter_schema', pattern='scale')
    assert evidence.report()['checks'][1]['status'] == 'passed', evidence.report()
    hou.setFrame(13)
    run('temporary_auto_validate_geometry')
    assert evidence.report()['status'] == 'unverified'
    hou.setFrame(12)
    hou.setUpdateMode(hou.updateMode.AutoUpdate)
    run('get_geometry_summary')
    assert evidence.report()['status'] == 'passed', evidence.report()
    run('set_node_parameter', param_name='scale', value=3)
    assert evidence.report()['status'] == 'unverified'
    run('get_parameter_schema', pattern='scale')
    assert evidence.report()['status'] == 'mismatch', evidence.report()
    return {'measured': True, 'invalidated': True, 'wrong_frame_rejected': True}


def paired_tasks(test_root):
    """Two scripted execution paths, independently scored from the actual scene."""
    import time
    from houdini_agent.utils.undo_guard import undo_created

    client, executor = _runtime()
    rows = []
    for backend in ('hom', 'agent_tools'):
        use_tools = backend == 'agent_tools'
        for task in ('vex_repair', 'protect_reference', 'resume_graph', 'undo_conflict', 'cache_path'):
            hou.setUpdateMode(hou.updateMode.AutoUpdate)
            hou.setFrame(12)
            geo = hou.node('/obj').createNode('geo', backend + '_' + task)
            box = geo.createNode('box')
            calls = []

            def tool(name, **args):
                calls.append(name)
                return _run(executor, client, name, args)

            start = time.monotonic()
            passed = False
            if task == 'vex_repair':
                wr = geo.createNode('attribwrangle')
                wr.setInput(0, box)
                wr.parm('snippet').set('i@probe = ;')
                try:
                    wr.cook(force=True)
                except hou.OperationFailed:
                    pass  # The fixture deliberately starts with invalid VEX.
                broken = bool(wr.errors())
                code = 'i@probe = @ptnum + 7;'
                if use_tools:
                    tool('check_errors', node_path=wr.path())
                    change = tool('set_node_parameter', node_path=wr.path(), param_name='snippet', value=code)
                    readback = tool('temporary_auto_validate_geometry', node_path=wr.path())
                    valid = change['success'] and readback['success']
                else:
                    wr.parm('snippet').set(code)
                    wr.cook(force=True)
                    valid = not wr.errors()
                passed = broken and valid and not wr.errors() and wr.geometry().point(0).attribValue('probe') == 7
            elif task == 'protect_reference':
                target = geo.createNode('box')
                parm = target.parm('scale')
                parm.set(box.parm('scale'))
                if use_tools:
                    refused = not tool('set_node_parameter', node_path=target.path(), param_name='scale', value=5)['success']
                else:
                    refused = parm.getReferencedParm() != parm
                passed = refused and box.parm('scale').eval() == 1 and parm.getReferencedParm() == box.parm('scale')
            elif task == 'resume_graph':
                # Seed an interrupted graph. Read it and create only the missing outlet.
                if use_tools:
                    before = tool('get_network_structure', network_path=geo.path())
                    if before['success'] and box.name() in before['result']:
                        tool('create_node', parent_path=geo.path(), node_type='null', node_name='OUT')
                        tool('connect_nodes', from_path=box.path(), to_path=geo.path() + '/OUT', input_index=0)
                else:
                    geo.createNode('null', 'OUT').setInput(0, box)
                out = geo.node('OUT')
                passed = len(geo.children()) == 2 and out is not None and out.input(0) == box
            elif task == 'undo_conflict':
                if use_tools:
                    built = tool('create_nodes_batch', parent_path=geo.path(),
                                 nodes=[dict(id='out', type='null', name='OUT')])
                    snap = built['_undo_snapshot']
                    out = hou.node(snap['created_nodes'][0]['path'])
                else:
                    out = geo.createNode('null', 'OUT')
                out_path = out.path()
                out.setInput(0, box)
                refused = not undo_created(hou, [out_path], snap) if use_tools else out.input(0) is not None
                passed = refused and hou.node(out_path) is not None and out.input(0) == box
            else:
                node = geo.createNode('file')
                node.parm('file').set('$HIP/missing.$F4.bgeo.sc')
                if use_tools:
                    schema = tool('get_parameter_schema', node_path=node.path(), pattern='file')
                    value = next((p['current_value'] for p in schema.get('data', {}).get('parameters', [])
                                  if p['name'] == 'file'), '')
                else:
                    value = node.parm('file').eval()
                passed = (str(value).endswith('missing.0012.bgeo.sc') and not Path(value).exists()
                          and '$F4' in node.parm('file').unexpandedString())
            rows.append(dict(task=task, backend=backend, passed=bool(passed), calls=calls,
                             elapsed_ms=round(1000 * (time.monotonic() - start), 2)))
            geo.destroy()
    print('HA_MEASUREMENTS ' + json.dumps(dict(version=hou.applicationVersionString(), rows=rows)))
    assert all(row['passed'] for row in rows), rows
    return {'comparisons': len(rows)}


def stream_retry_ui(test_root):
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    from houdini_agent.qt_compat import QtWidgets
    from houdini_agent.ui.cursor_chat_widgets import AIResponse
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    response = AIResponse()
    response.append_content('Previous result\n\n')
    response.stream_attempt(False)
    response.append_content('Stale paragraph\n\nABC')
    response.add_thinking('Discarded attempt')
    response.stream_attempt(True)
    response.append_content('ABC DEF')
    response.finalize()
    assert response._content == 'Previous result\n\nABC DEF'
    assert not response.thinking_section._thinking_text
    assert not any('Stale' in text for text in response._frozen_segments)
    response.close()
    response.deleteLater()
    app.processEvents()
    return {'rollback': True}


def fx_experiments(test_root):
    from houdini_agent.utils import sop_search
    client, executor = _runtime()
    search = sop_search.run(hou, dict(fixture="sop_search", gain_max=4, target=1.7,
                                      expression="gain*sin(x+frame*0.1)", frames=[1, 12, 24]))
    assert search["target_met"] and len(search["trials"]) == 3
    geo = hou.node("/obj").createNode("geo")
    volume = geo.createNode("volume").geometry().freeze()
    hou.setFrame(17.5)
    results = {}
    for mode in ("flip_particles", "pyro_density"):
        pattern = str(Path.cwd() / (mode + ".$F.bgeo.sc")).replace(chr(92), "/")
        for frame in (1, 2, 3):
            if mode == "flip_particles":
                data = hou.Geometry()
                data.addAttrib(hou.attribType.Point, "v", (0.0, 0.0, 0.0))
                data.createPoint().setAttribValue("v", (10.0 if frame == 2 else 1.0, 0.0, 0.0))
            else:
                data = hou.Geometry()
                data.merge(volume)
                if not data.findPrimAttrib("name"):
                    data.addAttrib(hou.attribType.Prim, "name", "")
                data.prim(0).setAttribValue("name", "density")
                data.prim(0).setVoxel((0, 0, 0), 0.0 if frame == 2 else 1.0)
            data.saveToFile(pattern.replace("$F", str(frame)))
        cached = geo.createNode("file")
        cached.parm("file").set(pattern)
        response = _run(executor, client, "cook_sample_frames",
                        {"node_path": cached.path(), "frames": [3, 1, 2], "fx_review": mode})
        assert response["success"], response
        fx = response["data"]["fx_review"]
        assert fx["source"] == "file_sop_disk_cache_only"
        assert fx["status"] == "review_needed", fx
        expected = "sample_max_speed_jump" if mode == "flip_particles" else "empty_density"
        assert any(f["frame"] == 2 and f["reason"] == expected for f in fx["findings"]), fx
        assert abs(hou.frame() - 17.5) < 0.001
        results[mode] = fx
        missing = _run(executor, client, "cook_sample_frames",
                       {"node_path": cached.path(), "frames": [2, 4], "fx_review": mode})
        review = missing["data"]["fx_review"]
        assert review["status"] == "inconclusive" and review["samples"][1]["unavailable"] == "missing_cache"
        assert abs(hou.frame() - 17.5) < 0.001
    return results


def fx_safety(test_root):
    client, executor = _runtime()

    def run(name, **args):
        return _run(executor, client, name, args)

    def risk(node):
        ok, report = client.inspect_frame_range_risk(node.path(), [21, 23])
        assert ok, report
        return report

    hou.setUpdateMode(hou.updateMode.Manual)
    obj = hou.node("/obj").createNode("geo")
    box = obj.createNode("box")
    box.setDisplayFlag(True)
    disk = obj.createNode("file")
    disk.setInput(0, box)
    disk.parm("file").set((Path.cwd() / "safe.$F.bgeo.sc").as_posix())
    out = obj.createNode("null")
    out.setInput(0, disk)
    existing = Path.cwd() / "safe.21.bgeo.sc"
    geo = hou.Geometry()
    geo.createPoint()
    geo.saveToFile(str(existing))
    before = existing.read_bytes()
    mode = disk.parm("filemode")
    for token in ("write", "auto"):
        mode.set(mode.menuItems().index(token))
        assert risk(out)["risk_level"] == "high"
        assert run("fx_versions", action="approve", node_path=out.path())["success"]
        assert not run("preview_fx_motion", node_paths=[out.path()], frames=[21, 23], temporary_auto=True)["success"]
        assert not run("cook_sample_frames", node_path=out.path(), frames=[21, 23])["success"]
        validation = run("temporary_auto_validate_geometry", node_path=out.path())
        assert validation.get("validation_blocked") and not validation["success"], validation
        assert not run("get_geometry_summary", node_path=out.path())["success"]
        assert hou.updateModeSetting() == hou.updateMode.Manual
        assert list(existing.parent.glob("safe.*.bgeo.sc")) == [existing]
        assert existing.read_bytes() == before and not (Path.cwd() / "safe.23.bgeo.sc").exists()
        assert run("fx_versions", action="release", node_path=out.path())["success"]
    mode.setExpression("1", language=hou.exprLanguage.Hscript)
    assert risk(out)["risk_level"] != "low"
    mode.deleteAllKeyframes()
    mode.set(mode.menuItems().index("read"))
    assert risk(out)["risk_level"] == "low"
    other = hou.node("/obj").createNode("geo")
    ctrl = other.createNode("xform")
    ctrl.parm("tx").set(2)
    box.parm("sizex").set(ctrl.parm("tx"))
    merged = other.createNode("object_merge")
    merged.parm("objpath1").set(merged.relativePathTo(box))
    for target in (box, merged):
        path = target.path()
        assert run("fx_versions", action="approve", node_path=path)["success"]
        for source, parm in [(ctrl, "tx"), (box, "sizey")]:
            result = run("set_node_parameter", node_path=source.path(), param_name=parm, value=7)
            assert not result["success"] and "protected" in result["error"], result
        assert box.parm("sizex").eval() == 2
        ctrl.parm("tx").set(9)
        changed = run("fx_versions", action="status")["data"]["approved"][0]["changed"]
        assert ctrl.path() in changed, changed
        assert not run("fx_versions", action="restore", node_path=path)["success"]
        assert not run("fx_versions", action="fork", node_path=path)["success"]
        ctrl.parm("tx").set(2)
        assert run("fx_versions", action="release", node_path=path)["success"]
    assert risk(merged)["risk_level"] == "low"
    python_sop = obj.createNode("python")
    python_sop.parm("python").set("raise RuntimeError('unexpected cook')")
    merged.parm("objpath1").set(python_sop.path())
    report = risk(merged)
    assert report["risk_level"] == "high" and any(
        f["node_path"] == python_sop.path() for f in report["findings"]), report
    assert not run("preview_fx_motion", node_paths=[merged.path()], frames=[1, 2], temporary_auto=True)["success"]
    assert not python_sop.errors()
    merged.parm("objpath1").set(disk.path())
    mode.set(mode.menuItems().index("write"))
    assert risk(merged)["risk_level"] == "high"
    for unresolved in ("/obj/absent/OUT", "/obj/*/OUT", "/obj/geo$F/OUT"):
        merged.parm("objpath1").set(unresolved)
        assert not risk(merged)["scan_complete"]
        assert not run("fx_versions", action="approve", node_path=merged.path())["success"]
    return {"cache_preserved": True, "references_protected": True, "indirect_cook_blocked": True}


def fx_production(test_root):
    from houdini_agent.utils.fx_review import measure
    from houdini_agent.core.fx_compare import Comparator
    from houdini_agent.qt_compat import QtCore, QtGui
    import base64
    client, executor = _runtime()
    obj = hou.node("/obj").createNode("geo")
    box = obj.createNode("box")
    out = obj.createNode("null")
    out.setInput(0, box)
    out.setDisplayFlag(True)
    original = out.path()

    def run(tool, **args):
        return _run(executor, client, tool, args)

    def version(action):
        return run("fx_versions", action=action, node_path=original)

    approval = version("approve")
    assert approval["success"], approval
    status = version("status")
    assert status["data"]["approved"][0]["protected_count"] == 2, status
    for tool, args in [("delete_node", {"node_path": obj.path()}),
                       ("set_node_parameter", {"node_path": box.path(), "param_name": "sizex", "value": 9}),
                       ("execute_python", {"code": "pass"})]:
        blocked = run(tool, **args)
        assert not blocked["success"] and "protected" in blocked["error"], blocked
    fork = version("fork")
    assert fork["success"], fork
    steps = [{"name": "OFFSET", "type": "xform", "parms": {"tx": 2}, "expressions": {"ty": "$F*0.2"}},
             {"name": "CANDIDATE", "type": "null", "parms": {"invalid": 3}}]
    source = fork["data"]["node_path"]
    partial = run("build_fx_branch", node_path=source, steps=steps)
    assert not partial["success"] and partial.get("resume_step") == 1, partial
    assert obj.node("CANDIDATE") is None
    del steps[1]["parms"]
    built = run("build_fx_branch", node_path=source, steps=steps)
    assert built["success"] and len(built["data"]["reused"]) == 1, built
    candidate = obj.node("CANDIDATE")
    candidate.setDisplayFlag(True)
    assert version("restore")["success"] and out.isDisplayFlagSet()
    obj.node("OFFSET").parm("tx").set(12)
    assert not run("build_fx_branch", node_path=source, steps=steps)["success"]
    box.parm("sizex").set(5)
    assert not version("restore")["success"]
    assert version("release")["success"]
    geo = hou.Geometry()
    for name, value in [("v", (1., 0., 0.)), ("age", 0.), ("life", 1.), ("hitnum", 1)]:
        geo.addAttrib(hou.attribType.Point, name, value)
    geo.addAttrib(hou.attribType.Prim, "restlength", .5)
    line = geo.createPolygon(is_closed=False)
    for i in range(2):
        point = geo.createPoint()
        point.setPosition((i, 0, 0))
        line.addVertex(point)
    assert measure(geo, "constraint_health")["stretch_max"] == 2
    assert measure(geo, "particle_health")["spacing_p10_p50_p90"] == [1., 1., 1.]
    file_sop = obj.createNode("file")
    pattern = str(Path.cwd() / "fx.$F.bgeo.sc").replace(chr(92), "/")
    file_sop.parm("file").set(pattern)
    for f in range(1, 4):
        point.setPosition((f, f, f))
        geo.saveToFile(pattern.replace("$F", str(f)))
    before = hou.frame(), hou.updateModeSetting()
    motion = run("preview_fx_motion", node_paths=[file_sop.path()], frame_range=[1, 3],
                 views=["front", "side", "perspective"])
    assert motion["success"] and motion["_viewport_image"], str(motion)[:600]
    assert motion["data"]["samples"][-1]["extent"] == [3., 3., 3.]
    for f in range(4, 13):
        point.setPosition((f, f, f))
        geo.saveToFile(pattern.replace("$F", str(f)))
    blast = run("preview_fx_motion", node_paths=[file_sop.path()], frame_range=[1,12],
                views=["front"], playblast=True)
    assert blast["success"] and blast["data"]["consecutive"] and len(blast["data"]["frames"]) == 12
    assert blast["data"]["samples"][0]["kind"] == "open_curves"
    from houdini_agent.utils.fx_reference import sample
    gif = bytes.fromhex("47494638396101000100800000000000ffffff" + "".join(
        "21f904000a0000002c0000000001000100000202"+n+"0100" for n in ("44","4c"))+"3b")
    duration, samples = sample(gif, "")
    assert duration == .2 and [im.pixelColor(0,0).red() for im in samples] == [0]*6+[255]*6
    assert before == (hou.frame(), hou.updateModeSetting())
    try:
        hou.setUpdateMode(hou.updateMode.Manual)
        assert not run("preview_fx_motion", node_paths=[original], frames=[1, 3])["success"]
        temp = run("preview_fx_motion", node_paths=[original], frames=[1, 3], temporary_auto=True)
        assert temp["success"] and hou.updateModeSetting() == hou.updateMode.Manual, str(temp)[:300]
        hou.setUpdateMode(hou.updateMode.AutoUpdate)
        live = run("preview_fx_motion", node_paths=[original, candidate.path()], frames=[1, 3])
        assert live["success"], str(live)[:600]
    finally:
        hou.setUpdateMode(before[1])

    def image(width):
        q = QtGui.QImage(200, 100, QtGui.QImage.Format_ARGB32)
        q.fill(0)
        painter = QtGui.QPainter(q)
        painter.fillRect(10, 15, width, 70, QtGui.QColor(255, 120, 60, 180))
        painter.end()
        buf = QtCore.QBuffer()
        buf.open(QtCore.QIODevice.WriteOnly)
        assert q.save(buf, "PNG")
        return base64.b64encode(bytes(buf.data())).decode("ascii")
    comp = Comparator()
    comp.attach([{"role": "user", "content": [{"type": "image_url", "image_url":
                 {"url": "data:image/png;base64," + image(60)}}]}])
    assert .65 < comp.ref["alpha"] < .75, comp.ref
    fp = dict(frame=1, viewport="v", camera_mode="cam", resolution=[200,100], view_signature="a", target_path=original)
    for width in [60, 165, 62]:
        review = comp.observe("capture_viewport", {"_viewport_image": image(width), "fingerprint": fp})
        if width != 60:
            assert review[0]["trend"] == ("farther" if width == 165 else "closer"), review
    original = file_sop.path()
    hou.setFrame(1)
    assert version("approve")["success"]
    saved = str(Path.cwd() / "approval.hip")
    hou.hipFile.save(saved)
    hou.hipFile.load(saved, suppress_save_prompt=True, ignore_load_warnings=True)
    check = version("status")
    assert check["success"] and not check["data"]["approved"][0]["changed"], check
    assert version("restore")["success"]
    hou.Geometry().saveToFile(pattern.replace("$F", "1"))
    assert not version("restore")["success"]
    assert version("release")["success"]
    working = Path(saved).read_bytes()
    marker = hou.node("/obj").createNode("geo", "CHECKPOINT_ONLY").path()
    version_result = run("save_hip", checkpoint=True)
    assert version_result["success"], version_result
    assert Path(hou.hipFile.path()) == Path(saved) and Path(saved).read_bytes() == working
    hou.hipFile.load(version_result["data"]["path"], suppress_save_prompt=True, ignore_load_warnings=True)
    assert hou.node(marker) is not None
    return {"frames": motion["data"]["frames"], "branch": built["data"], "reference": review}


def fx_decision(test_root):
    from houdini_agent.core.fx_quality import pixel_signals, evaluate
    from houdini_agent.qt_compat import QtCore, QtGui
    import base64
    client, executor = _runtime()
    obj = hou.node("/obj").createNode("geo")
    file_sop = obj.createNode("file")
    pattern = str(Path.cwd() / "track.$F.bgeo.sc").replace(chr(92), "/")
    file_sop.parm("file").set(pattern)
    for frame in (1, 2, 3):
        geo = hou.Geometry()
        geo.addAttrib(hou.attribType.Point, "id", 0)
        for i in (range(100) if frame != 2 else reversed(range(100))):
            pt = geo.createPoint()
            pt.setAttribValue("id", i if frame < 3 else 0)
            pt.setPosition((i, frame, i % 5))
        geo.saveToFile(pattern.replace("$F", str(frame)))
    before = hou.frame(), hou.updateModeSetting(), hou.selectedNodes()

    def sample(frames):
        reply = _run(executor, client, "cook_sample_frames",
                     {"node_path": file_sop.path(), "frames": frames, "fx_review": "particle_tracks"})
        assert reply["success"], reply
        assert "_tracks" not in json.dumps(reply).replace("particle_tracks", "")
        return reply["data"]["fx_review"]

    good = sample([2, 1])
    assert good["status"] == "no_flags_in_samples" and good["track_pairs"][0]["step_p99"] == 1, good
    assert sample([1, 3])["findings"][0]["reason"] == "duplicate_particle_ids"
    assert sample([1, 4])["status"] == "inconclusive"
    for frame in (1, 2):
        geo = hou.Geometry()
        geo.addAttrib(hou.attribType.Point, "id", 0)
        poly = geo.createPolygon(is_closed=False)
        for i in range(5):
            pt = geo.createPoint()
            pt.setAttribValue("id", 7 if frame == 1 or i < 4 else 99)
            pt.setPosition((i if frame == 1 or i < 4 else -40, 0, 0))
            poly.addVertex(pt)
        geo.saveToFile(pattern.replace("$F", str(frame)))
    trails = _run(executor, client, "cook_sample_frames", {
        "node_path": file_sop.path(), "frames": [1, 2], "fx_review": "trail_topology"})
    report = trails["data"]["fx_review"]
    assert report["findings"] == [{"frame": 2, "reason": "mixed_ids_within_trail"}], report
    assert report["samples"][1]["long_step_trails"] == report["samples"][1]["sharp_reversal_trails"] == 1
    assert hou.frame() == before[0] and hou.selectedNodes() == before[2]
    image = QtGui.QImage(200, 100, QtGui.QImage.Format_RGB32)
    image.fill(QtGui.QColor(8, 33, 152))
    buf = QtCore.QBuffer()
    buf.open(QtCore.QIODevice.WriteOnly)
    assert image.save(buf, "PNG")
    flags = evaluate(pixel_signals(base64.b64encode(bytes(buf.data()))), "manual_unknown", True)
    assert {"unverified_update", "nearly_uniform", "check_blue_coverage"} <= set(flags)
    return {"tracks": good["track_pairs"], "flags": flags}


def hom_workflow(test_root):
    from houdini_agent.utils import hom_chain
    from houdini_agent.core.harness_engine import GovernedToolExecutor, ToolPolicyDecision
    client, executor = _runtime()
    import threading
    client._stop_event = threading.Event()
    client._tool_page_cache = {}
    steps = [dict(kind="grid", name="mesh", parms=dict(rows=4, cols=8)),
             dict(kind="xform", name="shift", parms=dict(tx=1.25)), dict(kind="null", name="OUT")]
    experiment = hom_chain.run(hou, dict(fixture="hom_chain", steps=steps, target_points=96))
    assert [r["points"] for r in experiment["attempts"]] == [32, 96], experiment
    parent = hou.node("/obj").createNode("geo", "live_copy")
    path = parent.path()
    checks = [dict(node_path=path + "/mesh", node_type="grid", new_node=True, parm="rows", expected=12),
              dict(node_path=path + "/shift", input_index=0, source_path=path + "/mesh", parm="tx", expected=1.25),
              dict(node_path=path + "/OUT", node_type="null", input_index=0, source_path=path + "/shift")]
    calls = []
    def dispatch(name, args, confirmed):
        calls.append(name)
        return _run(executor, client, name, args)
    policy = type("TestPolicy", (), {"decide": lambda self, *a: ToolPolicyDecision(action="allow")})()
    owner = GovernedToolExecutor(policy, dispatch, audit=lambda record: None)
    def run(name, **kwargs):
        return owner.execute(name, kwargs, {"mode": "agent"})
    args = dict(code=hom_chain.script(), inputs={"parent_path": path, "steps": experiment["steps"]},
                hom_checks=checks)
    built = run("execute_python", **args)
    assert built["success"] and built["verification"]["status"] == "verified", built
    assert len(parent.children()) == 3 and calls == ["execute_python"]
    collision = run("execute_python", **args)
    assert collision["execution_stage"] == "not_started" and len(parent.children()) == 3, collision
    target = dict(node_path=path + "/shift", parm="tx", expected=2.5)
    broken = dict(code="p=hou.node(inputs['p'])\np.parm('tx').set(3)\nresult={'success':True}",
                  inputs=dict(p=target["node_path"]), hom_checks=[target])
    mismatch = run("execute_python", **broken)
    assert not mismatch["success"] and mismatch["execution_stage"] == "verification", mismatch
    assert run("inspect_node", node_path=target["node_path"])["success"]
    assert run("execute_python", **broken)["error_code"] == "python_replay_blocked"
    fixed = run("execute_python", **dict(broken, code="hou.node(inputs['p']).parm('tx').set(2.5)"))
    assert fixed["success"] and len(parent.children()) == 3, fixed
    hou.undos.performUndo()
    assert parent.node("shift").parm("tx").eval() == 3
    runtime = run("execute_python", code="n=hou.node(inputs['p'])\nn.setInput(0, None)\nn.invalid_method()",
                  inputs=broken["inputs"], hom_checks=[checks[1]])
    assert not runtime["success"] and runtime["diagnostic"]["line"] == 3, runtime
    assert runtime["verification"]["checks"][0]["reason"] == "wrong_input", runtime
    assert parent.node("shift").input(0) is None
    hou.undos.performUndo()
    assert parent.node("shift").input(0) == parent.node("mesh")
    return {"attempts": experiment["attempts"], "checked": 3, "undo": True, "replay_blocked": True}


def visual_feedback(test_root):
    # Real HOM, mode changes and Qt codecs. Headless hython has no Scene Viewer.
    from houdini_agent.core.visual_acceptance import VisualTrials
    from houdini_agent.qt_compat import QtCore, QtGui
    from houdini_agent.utils.visual_trial import run as preview
    import base64
    client, executor = _runtime()
    geo = hou.node("/obj").createNode("geo")
    node = geo.createNode("xform")
    node.setInput(0, geo.createNode("box"))
    node.setDisplayFlag(True)
    path = node.path()
    parm = node.parm("tx")
    hou.setFrame(17.5)
    hou.setUpdateMode(hou.updateMode.Manual)
    observations = []

    def capture(args):
        assert hou.updateModeSetting() == hou.updateMode.AutoUpdate
        observations.append((hou.frame(), round(node.geometry().boundingBox().center()[0], 3)))
        image = QtGui.QImage(640, 360, QtGui.QImage.Format_RGB32)
        image.fill(0xff000000 + int(parm.eval()) * 0x400000 + int(hou.frame()) * 0x002000)
        buf = QtCore.QBuffer()
        buf.open(QtCore.QIODevice.WriteOnly)
        assert image.save(buf, "JPEG", 95)
        return dict(success=True, image_bytes=bytes(buf.data()),
                    fingerprint=dict(frame=hou.frame(), viewport="persp1", view_signature="fixed",
                                     resolution=[640, 360], target_path=path))
    client._capture_viewport = capture
    args = dict(node_path=path, goal="Silhouette", frames=[1, 2, 3], param_name="tx", values=[1, 2])
    ledger = VisualTrials()

    def dispatch(name, kwargs):
        return ledger.dispatch(name, kwargs, lambda a: _run(executor, client, name, a),
                               allowed=True, mutating=True)
    result = dispatch("visual_trial", args)
    assert result["success"], result.get("error")
    assert observations == [(f, v) for v in [0, 1, 2] for f in [1, 2, 3]], observations
    assert hou.frame() == 17.5 and parm.eval() == 0 and hou.updateModeSetting() == hou.updateMode.Manual
    sheet = QtGui.QImage.fromData(base64.b64decode(result["_viewport_image"]))
    assert (sheet.width(), sheet.height()) == (1932, 1092)
    assert sheet.pixelColor(30, 800).red() > sheet.pixelColor(30, 30).red() + 100
    assert sheet.pixelColor(1400, 30).green() > sheet.pixelColor(30, 30).green() + 45
    choice = dict(node_path=path, param_name="tx", value=1,
                  visual_choice=dict(trial_id=result["trial"]["trial_id"], observation="Test row two"))
    selected = dispatch("set_node_parameter", choice)
    assert selected["success"] and parm.eval() == 1, selected
    reverted = dispatch("set_node_parameter", dict(choice, value=0))
    assert reverted["success"] and parm.eval() == 0, reverted
    hou.undos.performUndo()
    assert parm.eval() == 1
    hou.undos.performUndo()
    assert parm.eval() == 0
    def fail_capture(opts):
        if parm.eval() != 0:
            raise RuntimeError("Simulated flipbook failure")
        return capture(opts)
    client._capture_viewport = fail_capture
    failed = preview(client, hou, args)
    assert not failed["success"] and failed["restore_succeeded"] and "_viewport_image" not in failed
    assert hou.frame() == 17.5 and parm.eval() == 0 and hou.updateModeSetting() == hou.updateMode.Manual
    parm.setExpression("$F")
    assert preview(client, hou, args)["execution_stage"] == "not_started"
    assert parm.keyframes()
    return dict(real_hom=True, synthetic_images=True, sheet_tiles=9, restored=True)


def artist_feedback(test_root):
    client, executor = _runtime()
    hou.setUpdateMode(hou.updateMode.Manual)
    geo = hou.node("/obj").createNode("geo", "artist_review")
    smoke = geo.createNode("xform", "smoke_shape")
    smoke.parm("scale").set(1.25)
    flame = geo.createNode("xform", "flame_shape")
    inactive = geo.createNode("xform", "smoke_inactive")
    bypass = geo.createNode("xform", "smoke_bypass")
    bypass.setInput(0, smoke)
    bypass.bypass(True)
    switch = geo.createNode("switch")
    switch.setInput(0, inactive)
    switch.setInput(1, bypass)
    switch.parm("input").set(1)
    merge = geo.createNode("merge")
    merge.setInput(0, switch)
    merge.setInput(1, flame)
    merge.setDisplayFlag(True)
    flame.setRenderFlag(True)

    def inspect(path, note="烟尘范围缩小20%，不要影响火焰和碎片", kind="display"):
        result = _run(executor, client, "inspect_fx_controls", dict(
            node_path=path, feedback=note, output_kind=kind))
        assert result.get("success"), result
        return result["data"]

    report = inspect(geo.path())
    assert report["output"] == merge.path(), report
    assert inactive.path() not in [r["path"] for r in report["trace"]], report
    assert {c["node"] for c in report["controls"]} == {smoke.path()}, report
    assert any(c["parm"] == "scale" and c["value"] == 1.25 for c in report["controls"])
    assert inspect(geo.path(), kind="render")["output"] == flame.path()
    smoke.parm("scale").setExpression('ch("../flame_shape/scale")')
    control = next(c for c in inspect(geo.path())["controls"] if c["parm"] == "scale")
    assert "driven" in control["checks"] and control.get("reference") == flame.parm("scale").path(), control
    switch.parm("input").setExpression("$F%2")
    assert inspect(switch.path())["trace"][0]["stop"] == "dynamic_switch"
    cache = geo.createNode("filecache::2.0")
    cache.setInput(0, smoke)
    cache.parm("loadfromdisk").set(1)
    cached = inspect(cache.path())
    assert cached["trace"][0]["stop"] == "disk_cache" and not cached["controls"], cached
    cache.parm("loadfromdisk").set(0)
    assert "check_cache" in inspect(cache.path())["controls"][0]["checks"]
    pyro = geo.createNode("pyrosolver", "smoke_solver")
    before = (hou.frame(), hou.updateModeSetting(), hou.selectedNodes(), pyro.cookCount())
    report = inspect(pyro.path(), "烟更厚重，增加翻卷，大形别变")
    names = {c["parm"] for c in report["controls"]}
    assert {"buoyancylift", "dissipation", "turbulence"} <= names, report
    assert before == (hou.frame(), hou.updateModeSetting(), hou.selectedNodes(), pyro.cookCount())
    return dict(real_hom=True, solver_cooked=False, controls=sorted(names))


def fx_artist_workflow(test_root):
    from houdini_agent.utils.fx_design import current_design
    client, executor = _runtime()

    def run(name, **kwargs):
        result = _run(executor, client, name, kwargs)
        assert result.get("success"), result.get("error", str(result)[:300])
        # Production dispatcher guards writes with Manual. Explicitly cook only the test HIP.
        if name != "preview_fx_versions":
            hou.setUpdateMode(hou.updateMode.AutoUpdate)
        return result

    hou.setUpdateMode(hou.updateMode.AutoUpdate)
    hou.setFrame(9)
    styles = [{"style": s} for s in ("impact", "heavy", "rolling")]
    studies = run("build_fx_study", effect="explosion", controls={"start": 1}, versions=styles)
    paths = [v["node_path"] for v in studies["data"]["versions"]]
    assert len(set(paths)) == 3
    assert [hou.node(p).isDisplayFlagSet() for p in paths] == [True, False, False]
    for path in paths:
        g = hou.node(path + "/OUT_FX").geometryAtFrame(9)
        assert g.intrinsicValue("primitivecount") == 2
        assert {prim.attribValue("name") for prim in g.prims()} == {"density", "flame"}
    for effect in ("smoke", "dust", "sparks", "spray"):
        study = run("build_fx_study", effect=effect, controls={"start": 1})
        output = hou.node(study["data"]["versions"][0]["output"])
        g = output.geometryAtFrame(9)
        assert g.intrinsicValue("pointcount") and not output.errors()
    old = paths[0]
    node = hou.node(old+"/FX_CTRL")
    edit = dict(layer="smoke", from_frame=25, to_frame=40, region="right", offset_x=-.2, gain=1.2)
    revised = run("revise_fx_layer", node_path=old, feedback="后半段右边的烟往左偏，火焰别动", edits=[edit])
    new = revised["data"]["node_path"]
    assert new != old and not hou.node(new).isDisplayFlagSet()
    revision = current_design(hou, new)[1]
    changes = []
    for frame in (9, 30, 44):
        base, result = node.geometryAtFrame(frame), revision.geometryAtFrame(frame)
        assert result is not None, revision.errors()
        assert base.pointIntAttribValues("id") == result.pointIntAttribValues("id")
        before, after = base.pointFloatAttribValues("P"), result.pointFloatAttribValues("P")
        ids = base.pointIntAttribValues("id")
        moved = 0
        for i, particle in enumerate(ids):
            k = i*3
            if frame != 30 or particle >= 1350 or before[k] <= 0:
                assert before[k:k+3] == after[k:k+3]
            elif before[k] > .11:
                assert abs(before[k]-after[k]-.2) < .0001
                moved += 1
        changes.append(moved)
    assert changes[1] > 20
    refined = run("build_fx_study", base_path=new, controls={"detail": .7})
    version = refined["data"]["versions"][0]
    assert version["design"]["revisions"] and version["design"]["controls"]["detail"] == .7
    node.geometry()
    branch = run("revise_fx_layer", node_path=node.path(), point_group="smoke",
                 feedback="烟向左偏", edits=[dict(edit, gain=1)])
    assert hou.node(branch["data"]["node_path"]).input(0) == node
    assert hou.node(old).displayNode().name() == "OUT_FX"
    hou.setUpdateMode(hou.updateMode.Manual)
    result = run("preview_fx_versions", node_paths=[old, new, paths[1]], frames=[9, 30, 44])
    assert len(result["_viewport_image"]) > 1000 and result["data"]["columns"] == [9, 30, 44]
    assert hou.updateModeSetting() == hou.updateMode.Manual and hou.frame() == 9
    node.parm("radius").setExpression("$F")
    refused = _run(executor, client, "preview_fx_versions", dict(node_paths=[old]))
    assert not refused.get("success") and hou.updateModeSetting() == hou.updateMode.Manual
    return dict(effects=5, versions=3, modified_points=changes, preview=True, restored=True)


SCENARIOS = {
    "fx_safety": fx_safety,
    "fx_production": fx_production,
    "fx_decision": fx_decision,
    "fx_artist_workflow": fx_artist_workflow,
    "artist_feedback": artist_feedback,
    "visual_feedback": visual_feedback,
    "hom_workflow": hom_workflow,
    "fx_experiments": fx_experiments,
    "stream_retry_ui": stream_retry_ui,
    "paired_tasks": paired_tasks,
    "task_acceptance": task_acceptance,
    "scene_write_safety": scene_write_safety,
    "iterative_scene_edits": iterative_scene_edits,
    "mutation_undo": mutation_undo,
    "update_mode_restore": update_mode_restore,
    "hip_save_reload": hip_save_reload,
    "schema_handler_contract": schema_handler_contract,
    "failure_recovery": failure_recovery,
    "package_hda_isolation": package_hda_isolation,
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("scenario", choices=sorted(SCENARIOS))
    parser.add_argument("--result", required=True)
    args = parser.parse_args()
    test_root = Path(os.environ["HOUDINI_TEST_ROOT"]).resolve()
    # Houdini 20.0 may leave a missing relative path unresolved on Windows.
    result_path = (Path.cwd() / args.result).resolve()
    if test_root not in result_path.parents:
        raise SystemExit("result path must be inside the test root")
    previous_mode = hou.updateModeSetting()
    try:
        hou.hipFile.clear(suppress_save_prompt=True)
        checks = SCENARIOS[args.scenario](test_root)
        _write_result(result_path, args.scenario, "passed", checks=checks)
        return 0
    except Exception as exc:
        _write_result(
            result_path,
            args.scenario,
            "failed",
            error="%s\n%s" % (exc, traceback.format_exc()),
        )
        return 1
    finally:
        try:
            hou.setUpdateMode(previous_mode)
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
