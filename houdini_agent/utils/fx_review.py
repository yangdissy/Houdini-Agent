"""Measure cached frames or cooked SOP outputs without changing time."""
import math
from pathlib import Path

from .fx_health import CHECKS, GUIDES

MODES = tuple(CHECKS) + ('flip_particles', 'pyro_density', 'particle_tracks', 'trail_topology')


def cache_sample(hou, node, frame, mode):
    geo = cache_geometry(hou, node, frame)
    return geo if isinstance(geo, dict) else measure(geo, mode)


def cache_geometry(hou, node, frame):
    # Manual update can return stale empty geometry even after cook(force=True).
    # Read only the existing File SOP's resolved cache, never a caller-provided path.
    path = Path(node.parm('file').evalAtFrame(frame))
    if not path.is_absolute() or not path.name.lower().endswith(('.bgeo', '.bgeo.sc')):
        return {'unavailable': 'expected_absolute_bgeo_cache'}
    if not path.is_file():
        return {'unavailable': 'missing_cache'}
    if path.stat().st_size > 128 * 1024 * 1024:
        return {'unavailable': 'cache_file_budget'}
    geometry = hou.Geometry()
    geometry.loadFromFile(str(path))
    return geometry


def measure(geo, mode):
    if mode in CHECKS:
        return CHECKS[mode](geo)
    if mode == 'particle_tracks':
        return _tracks(geo)
    if mode == 'trail_topology':
        return _trails(geo)
    if mode == 'flip_particles':
        count = int(geo.intrinsicValue('pointcount'))
        if not count:
            return {'points': 0}
        if geo.findPointAttrib('v') is None:
            return {'points': count, 'unavailable': 'missing_v'}
        speeds = []
        sample_size = min(count, 128)
        for i in range(sample_size):
            point = geo.point(i * (count - 1) // max(1, sample_size - 1))
            velocity = point.attribValue('v')
            if not isinstance(velocity, tuple) or len(velocity) != 3:
                return {'points': count, 'unavailable': 'invalid_v'}
            speed = math.hypot(*velocity)
            if not math.isfinite(speed) or not all(map(math.isfinite, point.position())):
                return {'points': count, 'anomaly': 'nonfinite_particle'}
            speeds.append(speed)
        return {'points': count, 'sampled': len(speeds), 'sample_max_speed': max(speeds)}
    if mode != 'pyro_density':
        raise ValueError('Unknown FX mode')
    if geo.intrinsicValue('primitivecount') > 128:
        return {'unavailable': 'primitive_budget'}
    if geo.findPrimAttrib('name') is None:
        return {'unavailable': 'missing_field_names'}
    fields = [prim for prim in geo.prims() if prim.attribValue('name') == 'density']
    if len(fields) != 1:
        return {'unavailable': 'density_missing_or_ambiguous'}
    field = fields[0]
    if hasattr(field, 'activeVoxelCount'):
        size = field.activeVoxelCount()
    elif hasattr(field, 'volumeMax'):
        size = math.prod(field.resolution())
    else:
        return {'unavailable': 'not_a_volume'}
    info = {'voxels': size}
    if size > 4000000:
        return dict(info, unavailable='voxel_budget')
    if size == 0:
        return dict(info, anomaly='empty_density')
    low, high = field.volumeMin(), field.volumeMax()
    if not all(map(math.isfinite, (low, high))):
        return dict(info, anomaly='nonfinite_density_extrema')
    return dict(info, density_min=low, density_max=high)


def review(mode, reports, completed):
    rows = sorted(reports, key=lambda row: row['frame'])
    findings = []
    incomplete = not completed or len({r['frame'] for r in rows}) < 2
    previous = None
    pairs = []
    if mode == "particle_tracks":
        # Strip private geometry before returning or archiving the reports.
        tracks = [r["fx"].pop("_tracks", None) for r in rows]
        for i in range(1, len(rows)):
            if tracks[i-1] is None or tracks[i] is None or rows[i-1]["frame"] == rows[i]["frame"]:
                incomplete = True
                continue
            pair = _compare_tracks(tracks[i-1], tracks[i])
            pair.update(start=rows[i-1]["frame"], end=rows[i]["frame"])
            pairs.append(pair)
            if pair.get("concern"):
                findings.append({"frame": pair["end"], "reason": pair["concern"]})
    for row in rows:
        frame, data = row['frame'], row['fx']
        if data.get('unavailable') or row.get('errors') or row.get('warnings'):
            incomplete = True
        issue = data.get('anomaly')
        if data.get('points') == 0:
            issue = 'empty_particles'
        if 'density_max' in data:
            if data['density_max'] <= 0:
                issue = 'empty_density'
            elif data['density_min'] < 0:
                issue = 'negative_density'
        if issue:
            findings.append({'frame': frame, 'reason': issue})
        if previous:
            for key in ('points', 'sample_max_speed', 'density_max'):
                before, after = previous['fx'].get(key), data.get(key)
                if before is None or after is None or before == after:
                    continue
                if max(before, after) > 4 * min(before, after):
                    findings.append({'from': previous['frame'], 'frame': frame, 'reason': key + '_jump'})
        previous = row
    extra = {"track_pairs": pairs, "next_check": (
        "Inspect id stability, births/deaths, timestep and v before making trails. Do not connect by point order."
        if findings or incomplete else
        "Check sparse trails by id and side depth visually before glow. Samples do not prove continuity between frames."
    )} if mode == "particle_tracks" else {}
    if mode == "particle_tracks":
        extra["motion"] = motion_stats(tracks, [r["frame"] for r in rows])
    if mode == "trail_topology":
        extra["next_check"] = (
            "Review isolated trails. Check id versus point order first, split birth/death gaps, then inspect "
            "segment jumps and reversals. Reduce width or density only after verifying connectivity. "
            "Repeated ids within a single trail are expected.")
    if mode in GUIDES:
        extra["next_check"] = GUIDES[mode]
    return {**extra, 'mode': mode, 'status': 'inconclusive' if incomplete else (
        'review_needed' if findings else 'no_flags_in_samples'),
        'findings': findings, 'samples': [dict(frame=r['frame'], **r['fx']) for r in rows],
        'scope': 'Samples only. >4x changes are hints. Visual review required.'}


def _tracks(geo):
    import numpy as np
    n = int(geo.intrinsicValue("pointcount"))
    if not 0 < n <= 500000:
        return dict(points=n, unavailable="empty_or_over_particle_budget")
    attrib = geo.findPointAttrib("id")
    if attrib is None or attrib.size() != 1 or attrib.dataType().name() != "Int":
        return dict(points=n, unavailable="missing_integer_id")
    ids = np.asarray(geo.pointIntAttribValues("id"))
    pos = np.asarray(geo.pointFloatAttribValues("P")).reshape(-1, 3)
    if ids.size != n or len(pos) != n or not np.isfinite(pos).all():
        return dict(points=n, unavailable="invalid_particle_data")
    unique = int(np.unique(ids).size)
    if unique != n:
        return dict(points=n, duplicate_ids=n-unique, anomaly="duplicate_particle_ids")
    lo, hi = np.percentile(pos, [2, 98], axis=0)
    out = dict(points=n, span_p02_p98=(hi-lo).tolist(), _tracks=(ids, pos))
    if geo.findPointAttrib("v") is not None:
        vel = np.asarray(geo.pointFloatAttribValues("v"))
        if vel.size == 3*n and np.isfinite(vel).all():
            out["speed_p50"] = float(np.median(np.linalg.norm(vel.reshape(-1, 3), axis=1)))
        else:
            out["anomaly"] = "invalid_velocity"
    return out


def _compare_tracks(first, second):
    import numpy as np
    ids, pos = first
    other, current = second
    common, old, new = np.intersect1d(ids, other, assume_unique=True, return_indices=True)
    ratio = len(common) / min(len(ids), len(other))
    info = dict(common_ids=len(common), overlap=ratio)
    if ratio < .25:
        info["concern"] = "low_id_overlap"
    if len(common):
        steps = np.linalg.norm(current[new] - pos[old], axis=1)
        median, high = np.percentile(steps, [50, 99])
        info.update(step_p50=float(median), step_p99=float(high))
        if high > max(10 * median, 1e-8) and len(common) >= 100:
            info.setdefault("concern", "inspect_displacement_outliers")
        if high == 0:
            info.setdefault("concern", "stationary_or_stale_sample")
    return info


def _trails(geo):
    """Inspect sampled open polygon trails. Do not treat arbitrary surfaces as trails."""
    import numpy as np
    count = int(geo.intrinsicValue("primitivecount"))
    if not count:
        return {"unavailable": "missing_trail_primitives"}
    id_attr = geo.findPointAttrib("id")
    has_id = id_attr is not None and id_attr.size() == 1 and id_attr.dataType().name() == "Int"
    sampled = mixed = gaps = turns = segments = 0
    total_length = 0.
    arc, straight, thickness = [], [], []
    width = geo.findPointAttrib("width")
    limit = min(count, 96)
    for index in range(limit):
        prim = geo.prim(index * (count-1) // max(1, limit-1))
        if (prim.type().name() != "Polygon" or prim.isClosed() or
                not 2 <= prim.numVertices() <= 256):
            continue
        points = prim.points()
        pos = np.asarray([tuple(pt.position()) for pt in points])
        if not np.isfinite(pos).all():
            return {"anomaly": "nonfinite_trail"}
        sampled += 1
        if has_id and len({pt.attribValue(id_attr) for pt in points}) > 1:
            mixed += 1
        vectors = np.diff(pos, axis=0)
        lengths = np.linalg.norm(vectors, axis=1)
        segments += len(lengths)
        total_length += float(lengths.sum())
        arc.append(float(lengths.sum()))
        if arc[-1] > 1e-10:
            straight.append(float(np.linalg.norm(pos[-1]-pos[0])/arc[-1]))
        if width is not None and width.size() == 1:
            w = float(points[len(points)//2].attribValue(width))
            if np.isfinite(w) and w > 0:
                thickness.append(w)
        if len(lengths) >= 3 and max(lengths) > max(1e-8, 8*np.median(lengths)):
            gaps += 1
        products = lengths[:-1] * lengths[1:]
        dots = (vectors[:-1] * vectors[1:]).sum(axis=1)
        if np.any((products > 1e-12) & (dots < -.87 * products)):
            turns += 1
    result = dict(segments_per_unit=segments/total_length if total_length else None,
                  primitives=count, sampled_open_trails=sampled, mixed_id_trails=mixed if has_id else None,
                  long_step_trails=gaps, sharp_reversal_trails=turns)
    if arc:
        result.update(arc_length_p50=float(np.median(arc)), arc_length_p90=float(np.percentile(arc, 90)),
                      straightness_p50=float(np.median(straight)) if straight else None,
                      width_p50=float(np.median(thickness)) if thickness else None)
    if not sampled:
        result["unavailable"] = "no_supported_open_trails"
    elif not has_id:
        result["unavailable"] = "cannot_verify_id_continuity"
    if mixed:
        result["anomaly"] = "mixed_ids_within_trail"
    elif gaps or turns:
        result["anomaly"] = "inspect_trail_segments"
    return result

def motion_stats(tracks, frames):
    """Compare particles alive throughout. No guessed links across deaths or duplicate IDs."""
    if len(frames) < 3 or len(tracks) != len(frames) or any(t is None for t in tracks):
        return {"unavailable": "need_three_valid_id_samples"}
    import numpy as np
    dt = np.diff(frames)
    if not (dt > 0).all():
        return {"unavailable": "invalid_time_order"}
    common = tracks[0][0]
    for ids, _ in tracks[1:]:
        common = np.intersect1d(common, ids, assume_unique=True)
    if not len(common):
        return {"unavailable": "no_persistent_ids"}
    survival = len(common)/max(len(ids) for ids, _ in tracks)
    selected = common[np.linspace(0, len(common)-1, min(len(common), 8192), dtype=int)]
    path = []
    for ids, pos in tracks:
        order = np.argsort(ids)
        path.append(pos[order[np.searchsorted(ids[order], selected)]])
    delta = np.diff(path, axis=0)
    step = np.linalg.norm(delta, axis=2)
    speed = step/dt[:, None]
    arc = step.sum(axis=0)
    displacement = np.linalg.norm(path[-1]-path[0], axis=1)
    moving = arc > 1e-9
    norm = step[1:]*step[:-1]
    valid = norm > 1e-16
    cosine = (delta[1:]*delta[:-1]).sum(axis=2)[valid]/norm[valid]
    angle = np.degrees(np.arccos(np.clip(cosine, -1, 1)))
    velocity = delta/dt[:,None,None]
    accel = np.linalg.norm(np.diff(velocity, axis=0), axis=2)*2/(dt[1:]+dt[:-1])[:,None]
    # Subtract bulk acceleration. Coherent shell translation alone is not turbulence.
    local = velocity-np.median(velocity, axis=1, keepdims=True)
    residual = np.linalg.norm(np.diff(local, axis=0), axis=2)*2/(dt[1:]+dt[:-1])[:,None]
    result = dict(persistent_ids=int(len(common)), sampled_ids=len(selected), survival=round(survival, 5),
                  stationary_fraction=round(1-float(moving.mean()), 5),
                  confidence="low" if survival < .25 or len(selected)<20 or not valid.any() else "sampled",
                  scope="Local units per frame. Survivor sample only. Turning and residual acceleration are cues, not a turbulence score.")
    for key, values in (("speed", speed), ("turn_deg", angle), ("arc_length", arc),
                        ("straightness", displacement[moving]/arc[moving]), ("acceleration", accel),
                        ("residual_accel", residual)):
        if values.size:
            for q in (50,90):
                result[key+"_p"+str(q)] = round(float(np.percentile(values,q)), 8)
    return result
