"""Shared-scale SOP previews. Never change time or display."""
import json
import math

from .fx_preview import SIZE, _tile, _sheet, _play
from .fx_review import cache_geometry, _tracks, motion_stats, _trails


def choose_frames(hou, args):
    blast = args.get("playblast") is True
    frames = args.get("frames")
    if frames is None:
        start, end = args.get("frame_range") or hou.playbar.playbackRange()
        frames = sorted({math.ceil(start), round((start+end)/2), math.floor(end)})
        if blast:
            a, b = math.ceil(start), math.floor(end)
            frames = sorted({round(a+(b-a)*i/11) for i in range(12)})
        if start >= end or min(frames) < start or max(frames) > end:
            raise ValueError("Specify an active range with at least two integer frames")
    if not (2 <= len(frames) <= (12 if blast else 3) and all(type(f) is int and abs(f) <= 101000 for f in frames)
            and list(frames) == sorted(set(frames))):
        raise ValueError("Expected 2–12 increasing frames" if blast else "Expected two or three increasing integer frames")
    return list(frames)


def _cloud(geo):
    import numpy as np
    count = geo.intrinsicValue("pointcount")
    if geo.intrinsicValue("primitivecount") <= 128 and geo.findPrimAttrib("name"):
        grids = [p for p in geo.prims() if p.attribValue("name") == "density" and hasattr(p, "sample")]
        if len(grids) == 1:
            field = grids[0]
            box = field.boundingBox()
            low, high = np.array(tuple(box.minvec())), np.array(tuple(box.maxvec()))
            xyz = low + (np.indices((14,)*3).reshape(3, -1).T+.5)*(high-low)/14
            weights = np.array([field.sample(tuple(p.tolist())) for p in xyz])
            mask = weights > 0
            if not np.isfinite(weights).all() or not mask.any():
                raise ValueError("No finite positive density sampled")
            return xyz[mask], np.ones((mask.sum(), 3)), weights[mask], "density", int(mask.sum())
    if not 0 < count <= 500000:
        raise ValueError("Expected 1..500000 SOP points or a named density grid")
    indices = np.linspace(0, count-1, min(6000, count), dtype=int)
    xyz = np.asarray(geo.pointFloatAttribValues("P")).reshape(-1, 3)[indices]
    color = np.ones_like(xyz)
    cd = geo.findPointAttrib("Cd")
    if cd and cd.size() == 3:
        color = np.clip(np.asarray(geo.pointFloatAttribValues("Cd")).reshape(-1, 3)[indices], 0, 1)
    return xyz, color, np.ones(len(xyz)), "points", int(count)


def _project(xyz, view, center, span):
    x, y, z = (xyz-center).T
    if view == "side":
        return -z, y
    if view == "perspective":
        scale = 3*span/(3*span-(x+z)*.707)
        return (x-z)*.707*scale, y*scale
    return x, y


def _curves(geo):
    """Sample actual open polylines, never infer connectivity from point order."""
    import numpy as np
    n = geo.intrinsicValue("primitivecount")
    attrs = {k: geo.findPointAttrib(k) for k in ("Cd", "Alpha", "width")}
    curves = []
    for i in np.linspace(0, n-1, min(n, 240), dtype=int):
        prim = geo.prim(int(i))
        if prim.type().name() != "Polygon" or prim.isClosed() or not 2 <= prim.numVertices() <= 256:
            continue
        points = prim.points()
        xyz = np.asarray([tuple(pt.position()) for pt in points])
        mid = points[len(points)//2]
        def value(key, size, default):
            attr = attrs[key]
            return mid.attribValue(attr) if attr and attr.size() == size else default
        cd = np.clip(value("Cd", 3, (1., 1., 1.)), 0, 1).tolist()
        alpha = float(np.clip(value("Alpha", 1, .85), 0, 1))
        width = float(value("width", 1, 0.))
        if not np.isfinite(xyz).all() or not np.isfinite([*cd, alpha, width]).all():
            raise ValueError("Invalid polyline data")
        curves.append((xyz, cd, alpha, width))
    return curves


def _draw_curves(curves, view, center, span):
    from houdini_agent.qt_compat import QtGui, QtCore
    image = _tile([], (0, 0, 1))
    scale = SIZE*.78/span
    painter = QtGui.QPainter(image)
    try:
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        for xyz, color, alpha, width in curves:
            x, y = _project(xyz, view, center, span)
            pen = QtGui.QPen(QtGui.QColor.fromRgbF(*color, alpha))
            pen.setWidthF(min(12., max(.8, width*scale)))
            painter.setPen(pen)
            painter.drawPolyline(QtGui.QPolygonF([QtCore.QPointF(SIZE/2+u*scale, SIZE/2-v*scale)
                                                  for u,v in zip(x,y)]))
    finally:
        painter.end()
    return image


def preview(client, hou, args):
    previous = None
    try:
        paths = args["node_paths"]
        blast = args.get("playblast") is True
        frames = choose_frames(hou, args)
        views = args.get("views", ["front", "side"] if len(paths) == 1 else ["front"])
        if not (1 <= len(paths) <= 2 and 1 <= len(views)*len(paths) <= 3
                and set(views) <= {"front", "side", "perspective"}):
            raise ValueError("Use 1-2 SOP paths and up to three rows in total")
        nodes = []
        for path in paths:
            for start in range(0, len(frames), 3):
                ok, risk = client.inspect_frame_range_risk(path, frames[start:start+3])
                if not ok or risk.get("risk_level") != "low" or not risk.get("scan_complete"):
                    raise ValueError("Use an isolated existing cache. Risk scan blocked " + path)
            node = hou.node(path)
            if node.type().category().name() != "Sop":
                raise ValueError("Expected a SOP output")
            disk = node.type().name() == "file"
            nodes.append((node, disk))
        if any(not disk for _, disk in nodes) and hou.updateModeSetting() != hou.updateMode.AutoUpdate:
            if args.get("temporary_auto") is not True:
                raise ValueError("Manual update. Prefer isolated cache. Only with explicit consent use temporary_auto")
            previous = hou.updateModeSetting()
            hou.setUpdateMode(hou.updateMode.AutoUpdate)
        import numpy as np
        clouds, metrics, motion = [], [], {}
        for node, disk in nodes:
            samples, tracks = [], []
            for frame in frames:
                stop = getattr(client, "_stop_event", None)
                if stop is not None and stop.is_set():
                    raise ValueError("Motion preview cancelled")
                geo = cache_geometry(hou, node, frame) if disk else node.geometryAtFrame(frame)
                if isinstance(geo, dict):
                    raise ValueError(str(geo))
                if not disk and (node.errors() or node.warnings()):
                    raise ValueError("Review SOP cook messages before comparing")
                xyz, color, weights, kind, count = _cloud(geo)
                if not np.isfinite(xyz).all() or not np.isfinite(color).all():
                    raise ValueError("Invalid point data")
                curves = _curves(geo) if blast and kind == "points" else []
                if blast and kind == "points":
                    if curves:
                        if frame == frames[len(frames)//2]:
                            motion[node.path()] = {"trail_sample_frame": frame, "trails": _trails(geo)}
                    else:
                        tracks.append(_tracks(geo).get("_tracks"))
                if curves:
                    kind = "open_curves"
                    xyz = np.concatenate([c[0] for c in curves])
                elif blast and kind == "points":
                    attr = geo.findPointAttrib("Alpha")
                    if attr and attr.size() == 1:
                        indices = np.linspace(0, count-1, len(xyz), dtype=int)
                        weights = np.clip(np.asarray(geo.pointFloatAttribValues("Alpha"))[indices], 0, 1)
                        if not np.isfinite(weights).all():
                            raise ValueError("Invalid Alpha")
                samples.append((xyz, color, weights, kind, curves))
                metrics.append(dict(path=node.path(), frame=frame, kind=kind, count=count,
                                    center=xyz.mean(axis=0).tolist(), extent=np.ptp(xyz, axis=0).tolist()))
            if tracks:
                motion[node.path()] = motion_stats(tracks, frames)
            tracks.clear()
            clouds.append(samples)
        points = np.concatenate([c[0] for samples in clouds for c in samples])
        center = (points.min(axis=0)+points.max(axis=0))*.5
        span = max(float(np.linalg.norm(np.ptp(points, axis=0))), 1e-6)
        peak = max(float(c[2].max()) for samples in clouds for c in samples)
        rows, labels = [], []
        for path, samples in zip(paths, clouds):
            for view in views:
                row = []
                for xyz, color, weights, kind, curves in samples:
                    if curves:
                        row.append(_draw_curves(curves, view, center, span))
                        continue
                    x, y = _project(xyz, view, center, span)
                    density = kind == "density"
                    dots = [(float(u), float(v), span/18 if density else 0, tuple(rgb.tolist()),
                             min(1., float(a)/peak) if density else min(.85, float(a)))
                            for u, v, rgb, a in zip(x, y, color, weights)]
                    row.append(_tile(dots, (0, 0, SIZE*.78/span)))
                labels.append(path + " " + view)
                rows.append(row)
        image, columns = _sheet(rows, frames, wrap=True) if blast else _sheet(rows, frames)
        if args.get("play") and hou.isUIAvailable():
            _play(hou, labels, rows, frames)
        change = {}
        if len(paths) == 2 and all(path in motion for path in paths):
            a,b = (motion[path] for path in paths)
            for field in ("speed_p50", "turn_deg_p50", "straightness_p50", "residual_accel_p50", "survival"):
                if field in a and field in b:
                    change[field] = round(b[field]-a[field], 8)
            for field in ("arc_length_p50","width_p50","straightness_p50"):
                left, right = (m.get("trails",{}).get(field) for m in (a,b))
                if left is not None and right is not None:
                    change["trail_"+field] = round(right-left, 8)
        data = dict(frames=columns, rows=labels, samples=metrics, incomplete=False,
                    second_minus_first=change,
                    motion=motion, sheet_columns=min(4, len(columns)), playblast=blast,
                    consecutive=all(b-a == 1 for a,b in zip(columns,columns[1:])),
                    projection=[*center.tolist(), span],
                    scope="Shared local SOP coordinates. Sampled points, open curves or density. Fixed dark background. No final shading or camera evidence.")
        return dict(success=True, data=data, result=json.dumps(data), _viewport_image=image,
                    _image_media_type="image/jpeg", _image_prompt="Inspect shape, depth and motion across rows and frames. "
                    "Read left to right, wrapping every four frames per output. Compare candidate against original before accepting. "
                    + json.dumps({k:v for k,v in data.items() if k != "samples"}))
    except Exception as exc:
        return dict(success=False, error=str(exc))
    finally:
        if previous is not None:
            try:
                hou.setUpdateMode(previous)
                if hou.updateModeSetting() != previous:
                    raise RuntimeError("Failed to restore Houdini update mode")
            except Exception as exc:
                return dict(success=False, error=str(exc), restore_succeeded=False,
                            scene_consistency="unknown", replay_safe=False)
