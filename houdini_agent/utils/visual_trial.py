"""Bounded viewport comparisons. Only the approved ordinary write can keep a candidate."""
import base64
import hashlib
import json
import math
import uuid

_ALLOWED = {
    "xform": {"tx", "ty", "tz", "rx", "ry", "rz", "scale"},
    "box": {"scale", "sizex", "sizey", "sizez"},
    "sphere": {"scale", "radx", "rady", "radz"},
}


def view_signature(viewport):
    """Use both pose and projection. A camera path or perspective pane name alone can be stale."""
    try:
        matrices = (viewport.viewTransform(), viewport.ndcToCameraTransform())
        values = [round(float(x), 6) for m in matrices for x in m.asTuple()]
        if len(values) != 32 or not all(map(math.isfinite, values)):
            return None
        settings = viewport.settings()
        values.extend([str(viewport.type()), bool(settings.displayTextures())])
        return hashlib.sha256(repr(values).encode()).hexdigest()[:24]
    except Exception:
        return None


def _sheet(images, columns):
    from houdini_agent.qt_compat import QtCore, QtGui
    width, height = 640, 360
    sheet = QtGui.QImage(columns * (width + 4), (len(images) // columns) * (height + 4),
                         QtGui.QImage.Format_RGB32)
    sheet.fill(0xff202020)
    painter = QtGui.QPainter(sheet)
    try:
        for i, image in enumerate(images):
            tile = QtGui.QImage.fromData(image)
            if tile.isNull() or (tile.width(), tile.height()) != (width, height):
                raise ValueError("Invalid viewport image or resolution")
            painter.drawImage((i % columns) * (width + 4), (i // columns) * (height + 4), tile)
    finally:
        painter.end()
    stream = QtCore.QBuffer()
    stream.open(QtCore.QIODevice.WriteOnly)
    try:
        if not sheet.save(stream, "JPEG", 90):
            raise ValueError("Comparison image encoding failed")
        return base64.b64encode(bytes(stream.data())).decode("ascii")
    finally:
        stream.close()


def _target(client, hou, path, name):
    node = hou.node(path)
    if (node is None or node.path() != path or node.type().category().name() != "Sop"
            or not node.isDisplayFlagSet() or node.isBypassed()):
        raise ValueError("Select the active, displayed SOP output")
    if name is None:
        return node, None
    if name not in _ALLOWED.get(node.type().name(), ()):
        raise ValueError("Unsupported trial parameter")
    parm = node.parm(name)
    if (parm is None or node.isInsideLockedHDA() or not client._parameter_writability(node, parm)["writable"]
            or parm.keyframes() or parm.getReferencedParm() != parm or parm.parmTemplate().scriptCallback()):
        raise ValueError("Trial requires a writable, static parameter without references or callbacks")
    return node, parm


def _number(v):
    return type(v) in (int, float) and abs(v) <= 1000000


def _prepare(client, hou, args):
    path, frames, goal = args.get("node_path"), args.get("frames"), args.get("goal")
    name, values = args.get("param_name"), args.get("values", [])
    if (set(args) - {"node_path", "goal", "frames", "param_name", "values"}
            or not isinstance(path, str) or not path.startswith("/") or not isinstance(goal, str)
            or not goal.strip() or len(goal) > 240 or not isinstance(frames, list)
            or not 1 <= len(frames) <= 3 or not all(map(_number, frames)) or frames != sorted(set(frames))
            or not isinstance(values, list) or len(values) > 2 or not all(map(_number, values))
            or len(set(values)) != len(values) or bool(values) != ("values" in args)
            or bool(values) != ("param_name" in args) or (values and not isinstance(name, str))):
        raise ValueError("Use a goal, 1–3 increasing frames and optionally one parameter with 1–2 distinct values")
    ok, risk = client.inspect_frame_range_risk(path, frames)
    if not ok or risk.get("risk_level") != "low" or not risk.get("scan_complete"):
        raise ValueError("Unsafe or incomplete cook scan. Use an independent cached output.")
    node, parm = _target(client, hou, path, name)
    baseline = float(parm.rawValue()) if parm is not None else None
    if values and (not math.isfinite(baseline) or any(abs(v) > 10000 or math.isclose(v, baseline)
                   or (name.startswith(("scale", "size", "rad")) and not 0.001 <= v <= 100)
                   for v in values)):
        raise ValueError("Candidate out of range or equal to baseline")
    return node, parm, baseline


def _write(parm, value):
    parm.set(value, follow_parm_reference=False)
    if not math.isclose(float(parm.rawValue()), value, rel_tol=1e-6, abs_tol=1e-7):
        raise RuntimeError("Parameter readback mismatch")


def _sample(client, hou, node, frame, baseline_fp):
    stop = getattr(client, "_stop_event", None)
    if stop is not None and stop.is_set():
        raise RuntimeError("Visual trial cancelled")
    hou.setFrame(frame)
    node.cook(force=False)
    if node.errors() or node.needsToCook(hou.time()) or not node.isDisplayFlagSet():
        raise RuntimeError("Output unavailable or stale at frame %s" % frame)
    capture = client._capture_viewport({"target_path": node.path(), "width": 640, "height": 360})
    if not capture.get("success"):
        raise RuntimeError(capture.get("error", "Capture failed"))
    fp = capture["fingerprint"]
    if (not fp.get("view_signature") or not fp.get("viewport") or fp.get("frame") != frame
            or hou.frame() != frame or fp.get("target_path") != node.path()
            or (baseline_fp and baseline_fp != fp)):
        raise RuntimeError("View, projection, resolution, frame or target changed. Comparison rejected.")
    if stop is not None and stop.is_set():
        raise RuntimeError("Visual trial cancelled")
    return fp, capture["image_bytes"]


def run(client, hou, args):
    try:
        node, parm, baseline = _prepare(client, hou, args)
        frame0, mode0 = hou.frame(), hou.updateModeSetting()
        frames, values = args["frames"], args.get("values", [])
        identity = [hou.hipFile.path(), node.sessionId()]
    except Exception as exc:
        return {"success": False, "error": str(exc), "execution_stage": "not_started"}
    pictures, fingerprints, restore_errors = [], [], []
    error = None
    touched = False
    try:
        with hou.undos.disabler():
            try:
                if mode0 != hou.updateMode.AutoUpdate:
                    hou.setUpdateMode(hou.updateMode.AutoUpdate)
                for row, value in enumerate([baseline] + values):
                    if row:
                        touched = True
                        _write(parm, value)
                    for col, frame in enumerate(frames):
                        fp, image = _sample(client, hou, node, frame, fingerprints[col] if row else None)
                        if not row:
                            fingerprints.append(fp)
                        pictures.append(image)
            finally:
                # Each restore is independent. A failed parameter reset must not skip frame/mode.
                if touched:
                    try:
                        if parm.keyframes() or parm.isLocked() or parm.getReferencedParm() != parm:
                            raise RuntimeError("Parameter became driven or locked")
                        _write(parm, baseline)
                    except Exception:
                        restore_errors.append("parameter")
                try:
                    hou.setFrame(frame0)
                    if hou.frame() != frame0:
                        restore_errors.append("frame")
                except Exception:
                    restore_errors.append("frame")
                try:
                    if hou.updateModeSetting() != mode0:
                        hou.setUpdateMode(mode0)
                    if hou.updateModeSetting() != mode0:
                        restore_errors.append("update_mode")
                except Exception:
                    restore_errors.append("update_mode")
        if not restore_errors:
            pixels = _sheet(pictures, len(frames))
    except Exception as exc:
        error = str(exc) or type(exc).__name__
    if restore_errors:
        return {"success": False, "restore_succeeded": False, "scene_consistency": "unknown",
                "replay_safe": False, "error": "Stop writes. Visual trial restore failed for " + ", ".join(restore_errors)}
    if error:
        return {"success": False, "restore_succeeded": True, "error": error}
    trial = dict(trial_id=uuid.uuid4().hex, node_path=args["node_path"], param_name=args.get("param_name"),
                 baseline=baseline, values=values, frames=frames, goal=args["goal"], identity=identity)
    summary = {k: v for k, v in trial.items() if k != "identity"}
    prompt = ("Viewport contact sheet. Columns left to right are frames %s. Rows top to bottom are "
              "the restored baseline then candidates %s. Check visibility first. Compare the same columns "
              "for each row, and motion across columns. Name concrete frame evidence for improvement or "
              "regression. If unclear or baseline wins, keep it. No edits unless explicitly requested. "
              "For an authorized improvement use set_node_parameter with visual_choice.trial_id and "
              "visual_choice.observation. Verify the committed view again." % (frames, values))
    return {"success": True, "restore_succeeded": True, "trial": trial,
            "result": "Preview restored. Visual judgment pending. " + json.dumps(summary, ensure_ascii=False),
            "_viewport_image": pixels, "_image_media_type": "image/jpeg", "_image_prompt": prompt}


def check_current(client, hou, trial):
    node, parm = _target(client, hou, trial["node_path"], trial["param_name"])
    if ([hou.hipFile.path(), node.sessionId()] != trial["identity"]
            or float(parm.rawValue()) != trial["baseline"]):
        raise ValueError("Scene, node or original parameter changed since preview")
