"""Child of run_host_benchmark.py. Only run in the isolated test process."""
import json
import os
from pathlib import Path
import sys
import time

import hou
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
FRAMES = list(range(1, 10))
COUNT = 192 * 96
SEED = """
for (int i = 0; i < 192*96; i++) {
    float x = ((i%192 + rand(i+13))/192.0 - .5)*8;
    float y = ((i/192 + rand(i+715))/96.0 - .5)*2;
    int pt = addpoint(0, set(x, y, .2*rand(i+351)));
    setpointattrib(0, "id", pt, i);
}
"""

# A moving sheet with transverse compression, shear and a travelling wave.
# The control has the same seeds and transport with compression switched off.
FLOW = """
float t = @Frame - 1;
float q = @P.y;
float k = 5 * M_PI;
float compression = .80 + .15*sin(1.55*@P.x + 5*q);
float lane = q + STRENGTH * compression * sin(k*q)/k;
float speed = .081 + .021*cos(4*lane) + .009*sin(8*lane);
@P.x += t * speed;
float phase = .9*@P.x - .035*t;
@P.y = lane + .53*sin(phase);
@P.z += .14*sin(phase+lane);
v@v = set(speed, .53*cos(phase)*(.9*speed-.035),
          .14*cos(phase+lane)*(.9*speed-.035)) / @TimeInc;
"""


def check_sources():
    sources = {}
    for name, module in list(sys.modules.items()):
        if name.split(".")[0] in ("houdini_agent", "shared") and getattr(module, "__file__", None):
            sources[name] = str(Path(module.__file__).resolve().relative_to(ROOT))
    assert "houdini_agent.utils.mcp.client" in sources
    assert "houdini_agent.core.houdini_main_thread_executor" in sources
    return sources


def benchmark_edits(call, parent, executor):
    for kind, name in (("box", "box"), ("null", "OUT")):
        created = call("create_node", parent_path=parent, node_type=kind, node_name=name)
        assert created["verification"]["node_path"] == parent + "/" + name
    box, out = hou.node(parent + "/box"), hou.node(parent + "/OUT")
    call("connect_nodes", from_path=box.path(), to_path=out.path(), input_index=0, output_index=0)
    assert out.input(0) == box
    call("set_node_parameter", expect=False, node_path=box.path(), param_name="no_such_parm", value=2)
    assert box.parm("scale").eval() == 1
    assert hou.updateModeSetting() == hou.updateMode.Manual
    probe = call("cook_node", node_path=out.path(), expect=None)
    dirty = out.needsToCook(hou.time())
    geo = out.geometry()
    manual = dict(success=probe["success"], points=geo.intrinsicValue("pointcount") if geo else 0,
                  dirty=dirty)
    call("set_update_mode", mode="auto")
    executor.set_explicit_update_mode("auto")
    assert hou.updateModeSetting() == hou.updateMode.AutoUpdate
    times = []
    for i in range(35):
        scale = 2 + i % 3
        start = time.perf_counter()
        call("set_node_parameter", node_path=box.path(), param_name="scale", value=scale)
        cooked = call("cook_node", node_path=out.path(), force=False)
        times.append((time.perf_counter() - start) * 1000)
        assert not json.loads(cooked["result"])["errors"] and not out.errors()
        assert box.parm("scale").eval() == scale and out.input(0) == box
        assert not out.needsToCook(hou.time())
        geometry = out.geometry()
        assert geometry.intrinsicValue("pointcount") == 8, (geometry, out.errors(), manual)
        assert geometry.intrinsicValue("primitivecount") == 6
        assert tuple(geometry.boundingBox().sizevec()) == (scale,) * 3
    warm = times[5:]
    return dict(p50=float(np.median(warm)), p95=float(np.percentile(warm, 95)), samples=warm), manual


def points(node, frame):
    geo = node.geometryAtFrame(frame)
    assert geo is not None and not node.errors(), node.errors()
    assert geo.intrinsicValue("primitivecount") == 0
    ids = np.asarray(geo.pointIntAttribValues("id"))
    order = np.argsort(ids)
    assert np.array_equal(ids[order], np.arange(COUNT))
    pos = np.asarray(geo.pointFloatAttribValues("P")).reshape(-1, 3)[order]
    assert np.isfinite(pos).all()
    return pos


def metrics(sequence):
    # Undo only the fixture's large-scale bend. Bin the interior of the moving
    # sheet at identical locations in both versions, excluding empty borders.
    profiles = []
    for frame, pos in zip(FRAMES, sequence):
        x, y = pos[:, 0], pos[:, 1]
        offset = y - .53 * np.sin(.9*x - .035*(frame-1))
        cells, _, _ = np.histogram2d(x, offset, bins=(8, 40), range=((-3, 3), (-1, 1)))
        profiles.append(cells / cells.mean(axis=1, keepdims=True))
    profiles = np.asarray(profiles)
    # Contrast in each section and agreement of dense bands across sections.
    contrast = profiles.std(axis=2).mean(axis=1)
    organized = profiles.mean(axis=1).std(axis=1)
    delta = np.diff(sequence, axis=0)
    steps = np.linalg.norm(delta, axis=2)
    acceleration = np.linalg.norm(np.diff(delta, axis=0), axis=2)
    # Compare directions within local XY cells, independently of point order.
    alignment = []
    for pos, step, length in zip(sequence, delta, steps):
        cells = np.floor(pos[:, :2] * 4).astype(int)
        _, index = np.unique(cells, axis=0, return_inverse=True)
        direction = step / np.maximum(length[:, None], 1e-9)
        sums = np.zeros((index.max() + 1, 3))
        np.add.at(sums, index.ravel(), direction)
        alignment.append(np.linalg.norm(sums, axis=1).sum() / len(step))
    return dict(min_contrast=float(contrast.min()), min_band_cv=float(organized.min()),
                min_alignment=float(min(alignment)),
                max_band_cv=float(organized.max()), min_step=float(steps.min()),
                max_step=float(steps.max()), max_accel=float(acceleration.max()),
                min_forward_cos=float(np.min(delta[:, :, 0] / np.maximum(steps, 1e-9))))


def continuous(stats):
    return (stats["min_step"] > .03 and stats["max_step"] < .15
            and stats["max_accel"] < .01 and stats["min_forward_cos"] > .8
            and stats["min_alignment"] > .99)


def projection(sequence):
    tiles = []
    for pos in sequence[::4]:
        density, _, _ = np.histogram2d(pos[:, 0], pos[:, 1], bins=(540, 204),
                                       range=((-4.3, 5.3), (-1.8, 1.8)))
        tile = 1 - np.exp(-density.T[::-1] * .55)
        tiles.append(np.pad(tile, 3))
    return np.hstack(tiles)


def particle_case(call, parent, dest):
    from houdini_agent.qt_compat import QtGui

    def wrangle(name, code, mode):
        call("create_wrangle_node", parent_path=parent, node_name=name, run_over=mode, vex_code=code)
        return hou.node(parent + "/" + name)

    seed = wrangle("seed", SEED, "Detail")
    images, results = [], {}
    for name, strength in (("control", "0.0"), ("flow", "1.0")):
        code = FLOW.replace("STRENGTH", strength)
        node = wrangle(name, code, "Points")
        call("connect_nodes", from_path=seed.path(), to_path=node.path(), input_index=0, output_index=0)
        assert node.input(0) == seed
        if name == "flow":
            call("set_node_parameter", node_path=node.path(), param_name="snippet", value="@P.x = ;")
            broken = call("cook_node", expect=None, node_path=node.path())
            assert node.errors() and (not broken["success"] or json.loads(broken["result"])["errors"])
            results["bad_cook_success"] = broken["success"]
            call("set_node_parameter", node_path=node.path(), param_name="snippet", value=code)
        restored = call("cook_node", node_path=node.path())
        assert not json.loads(restored["result"])["errors"] and not node.errors()
        assert hou.updateModeSetting() == hou.updateMode.AutoUpdate
        before = hou.frame()
        start = time.perf_counter()
        for offset in range(0, len(FRAMES), 3):
            frames = FRAMES[offset:offset+3]
            report = call("cook_sample_frames", node_path=node.path(), frames=frames,
                          fx_review="particle_tracks")["data"]
            assert report["restore_succeeded"] and hou.frame() == before
            review = report["fx_review"]
            assert review["status"] == "no_flags_in_samples", report
            assert [row["frame"] for row in review["samples"]] == frames
            assert len(review["track_pairs"]) == 2
            assert all(pair["common_ids"] == COUNT for pair in review["track_pairs"])
        elapsed = (time.perf_counter() - start) * 1000
        sequence = np.stack([points(node, f) for f in FRAMES])
        stats = metrics(sequence)
        assert continuous(stats), stats
        results[name] = dict(stats, review_ms=elapsed, agent_status=review["status"])
        images.append(projection(sequence))
    pixels = np.ascontiguousarray(np.vstack(images)[:, :, None] * [155, 224, 255], dtype=np.uint8)
    height, width, _ = pixels.shape
    image = QtGui.QImage(pixels.data, width, height, width*3, QtGui.QImage.Format_RGB888)
    assert image.save(str(dest / "comparison.png"))
    assert results["control"]["max_band_cv"] < .15, results
    assert results["flow"]["min_band_cv"] > .50 and results["flow"]["min_contrast"] > .50, results
    sequence[4] = np.roll(sequence[4], 100, axis=0)
    assert not continuous(metrics(sequence)), "scrambled particle tracks went undetected"
    call("set_node_flags", node_path=node.path(), display=True, render=True)
    assert node.isDisplayFlagSet()
    return results


def main():
    scratch = Path(os.environ["HOUDINI_TEST_ROOT"]).resolve()
    dest = Path(sys.argv[1]).resolve(strict=True)
    if (not __debug__ or hou.isUIAvailable() or Path.cwd().resolve() != scratch / "artifacts"
            or dest.parent != scratch.parent.parent or any(dest.iterdir())
            or scratch not in Path(hou.getenv("HOUDINI_USER_PREF_DIR")).resolve().parents):
        raise RuntimeError("Expected a fresh isolated hython with assertions enabled")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from houdini_scenarios import _run, _runtime
    check_sources()
    client, executor = _runtime()

    def call(tool, expect=True, **args):
        result = _run(executor, client, tool, args)
        if expect is not None:
            assert result.get("success") is expect, (tool, result)
        return result

    hou.hipFile.clear(suppress_save_prompt=True)
    hou.setFps(24)
    hou.setFrame(12)
    parent = "/obj/bench"
    call("create_node", node_type="geo", parent_path="/obj", node_name="bench")
    edits, manual = benchmark_edits(call, parent, executor)
    flow = particle_case(call, parent, dest)
    assert hou.frame() == 12 and not executor.is_blocked()
    hip = dest / "synthetic.hip"
    hou.hipFile.save(str(hip))
    hou.hipFile.load(str(hip), suppress_save_prompt=True)
    display = hou.node(parent).displayNode()
    assert display.path() == parent + "/flow"
    assert points(display, 5).shape == (COUNT, 3)
    evidence = dict(houdini=hou.applicationVersionString(), python=sys.version.split()[0],
                    worktree=str(ROOT), sources=check_sources(), edit_ms=edits, flow=flow,
                    frames=FRAMES, particles=COUNT, manual_cook=manual)
    (dest / "report.json").write_text(json.dumps(evidence, indent=2, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    main()
