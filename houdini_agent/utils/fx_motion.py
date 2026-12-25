"""Shared-scale SOP previews. Never change time or display."""
import json
import math

from .fx_preview import SIZE, _tile, _sheet, _play
from .fx_review import cache_geometry


def choose_frames(hou, args):
    frames = args.get("frames")
    if frames is None:
        start, end = args.get("frame_range") or hou.playbar.playbackRange()
        frames = sorted({math.ceil(start), round((start+end)/2), math.floor(end)})
        if start >= end or min(frames) < start or max(frames) > end:
            raise ValueError("Specify an active range with at least two integer frames")
    if not (2 <= len(frames) <= 3 and all(type(f) is int for f in frames)
            and list(frames) == sorted(set(frames))):
        raise ValueError("Expected two or three increasing integer frames")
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


def preview(client, hou, args):
    previous = None
    try:
        paths = args["node_paths"]
        frames = choose_frames(hou, args)
        views = args.get("views", ["front", "side"] if len(paths) == 1 else ["front"])
        if not (1 <= len(paths) <= 2 and 1 <= len(views)*len(paths) <= 3
                and set(views) <= {"front", "side", "perspective"}):
            raise ValueError("Use 1-2 SOP paths and up to three rows in total")
        nodes = []
        for path in paths:
            ok, risk = client.inspect_frame_range_risk(path, frames)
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
        clouds, metrics = [], []
        for node, disk in nodes:
            samples = []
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
                samples.append((xyz, color, weights, kind))
                metrics.append(dict(path=node.path(), frame=frame, kind=kind, count=count,
                                    center=xyz.mean(axis=0).tolist(), extent=np.ptp(xyz, axis=0).tolist()))
            clouds.append(samples)
        points = np.concatenate([c[0] for samples in clouds for c in samples])
        center = (points.min(axis=0)+points.max(axis=0))*.5
        span = max(float(np.linalg.norm(np.ptp(points, axis=0))), 1e-6)
        peak = max(float(c[2].max()) for samples in clouds for c in samples)
        rows, labels = [], []
        for path, samples in zip(paths, clouds):
            for view in views:
                row = []
                for xyz, color, weights, kind in samples:
                    x, y = _project(xyz, view, center, span)
                    density = kind == "density"
                    dots = [(float(u), float(v), span/18 if density else 0, tuple(rgb.tolist()),
                             min(1., float(a)/peak) if density else .85)
                            for u, v, rgb, a in zip(x, y, color, weights)]
                    row.append(_tile(dots, (0, 0, SIZE*.78/span)))
                labels.append(path + " " + view)
                rows.append(row)
        image, columns = _sheet(rows, frames)
        if args.get("play") and hou.isUIAvailable():
            _play(hou, labels, rows, frames)
        data = dict(frames=columns, rows=labels, samples=metrics, incomplete=False,
                    projection=[*center.tolist(), span],
                    scope="Shared local SOP coordinates. Sampled points or density only. No camera, shading or continuous playback evidence.")
        return dict(success=True, data=data, result=json.dumps(data), _viewport_image=image,
                    _image_media_type="image/jpeg", _image_prompt="Inspect shape, depth and motion across rows and frames. "
                    "Compare candidate against original before accepting. " + json.dumps(data))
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
