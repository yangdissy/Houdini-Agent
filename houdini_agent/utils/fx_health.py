"""Bounded diagnostic samples. Missing measurements remain unknown."""
import math


def particles(geo):
    import numpy as np
    n = int(geo.intrinsicValue("pointcount"))
    if not n:
        return {"points": 0}
    if n > 500000:
        return {"points": n, "unavailable": "point_budget"}
    xyz = np.asarray(geo.pointFloatAttribValues("P")).reshape(n, 3)
    if not np.isfinite(xyz).all():
        return {"anomaly": "nonfinite_particle"}
    indices = np.linspace(0, n-1, min(512, n), dtype=int)
    data = dict(points=n, sampled=len(indices), extent=np.ptp(xyz, axis=0).tolist(), missing=[])
    if n > 1:
        # Spacing to the full cloud, never to the downsample alone.
        distances = []
        for i in indices[:min(len(indices), max(8, 4000000//n))]:
            d = xyz-xyz[i]
            d2 = np.einsum("ij,ij->i", d, d)
            d2[i] = np.inf
            distances.append(math.sqrt(float(d2.min())))
        data["spacing_p10_p50_p90"] = lo, mid, hi = np.percentile(distances, [10, 50, 90]).tolist()
        if lo <= 1e-10 or hi > 10*mid:
            data["anomaly"] = "inspect_clustering_or_outliers"
    attrs = {}
    for name, size in (("v", 3), ("force", 3), ("age", 1), ("life", 1), ("hitnum", 1),
                       ("pscale", 1), ("collision", 1)):
        attr = geo.findPointAttrib(name)
        if not attr or attr.size() != size or attr.dataType().name() not in ("Int", "Float"):
            data["missing"].append(name)
            continue
        a = np.asarray([geo.point(int(i)).attribValue(attr) for i in indices], dtype=float)
        if not np.isfinite(a).all():
            return dict(data, anomaly="nonfinite_" + name)
        attrs[name] = a
        if size == 3:
            data[name+"_mean"] = a.mean(axis=0).tolist()
            data[name+"_max_length"] = float(np.linalg.norm(a, axis=1).max())
        else:
            data[name+"_range"] = [float(a.min()), float(a.max())]
    if "v" not in attrs:
        data["unavailable"] = "missing_v"
    if "age" in attrs and "life" in attrs:
        data["expired_fraction"] = float(np.mean(attrs["age"] >= attrs["life"]))
        if np.any(attrs["life"] <= 0):
            data["anomaly"] = "nonpositive_lifetime"
    if "pscale" in attrs and n > 1:
        data["median_spacing_to_diameter"] = mid/max(1e-10, 2*float(np.median(attrs["pscale"])))
    return data


def constraints(geo):
    count = int(geo.intrinsicValue("primitivecount"))
    if not count:
        return {"unavailable": "missing_constraints"}
    ratios, broken, missing, zero = [], 0, [], 0
    for name in ("restlength", "broken", "constraint_name", "strength"):
        if not geo.findPrimAttrib(name):
            missing.append(name)
    limit = min(count, 256)
    for i in range(limit):
        prim = geo.prim(i*(count-1)//max(1, limit-1))
        if "broken" not in missing:
            broken += int(bool(prim.attribValue("broken")))
        if prim.numVertices() != 2 or "restlength" in missing:
            continue
        a, b = prim.points()
        rest = float(prim.attribValue("restlength"))
        length = (a.position()-b.position()).length()
        if not all(map(math.isfinite, (length, rest))):
            return {"anomaly": "nonfinite_constraint"}
        if rest <= 0:
            zero += 1
            continue
        ratios.append(length/rest)
    data = dict(constraints=count, sampled=limit, measured_pairs=len(ratios), missing=missing,
                zero_rest=zero, broken=None if "broken" in missing else broken)
    if ratios:
        data.update(stretch_max=max(ratios), stretch_min=min(ratios))
        if max(ratios) > 1.5:
            data["anomaly"] = "check_stretch_and_substeps"
    elif "broken" in missing:
        data["unavailable"] = "no_supported_pair_restlength_or_broken"
    if broken:
        data["anomaly"] = "inspect_broken_constraints"
    return data


def fields(geo):
    import numpy as np
    if geo.intrinsicValue("primitivecount") > 128 or not geo.findPrimAttrib("name"):
        return {"unavailable": "expected_named_fields_within_budget"}
    grids, data = {}, {}
    for p in geo.prims():
        name = p.attribValue("name")
        if name not in ("density", "temperature", "flame", "vel", "vel.x", "vel.y", "vel.z", "collision"):
            continue
        if name in grids or not hasattr(p, "sample"):
            return {"unavailable": "ambiguous_or_unsupported_field"}
        size = p.activeVoxelCount() if hasattr(p, "activeVoxelCount") else math.prod(p.resolution())
        if size > 4000000:
            return {"unavailable": "voxel_budget"}
        grids[name] = p
        if not name.startswith("vel"):
            low, high = float(p.volumeMin()), float(p.volumeMax())
            if not math.isfinite(low+high):
                return {"anomaly": "nonfinite_field"}
            data[name+"_min"], data[name+"_max"] = low, high
    components = ("vel.x", "vel.y", "vel.z")
    data["available"] = sorted(grids)
    if "vel" not in grids and not all(k in grids for k in components):
        return dict(data, unavailable="missing_velocity_grid")
    grid = grids["vel"] if "vel" in grids else grids["vel.x"]
    box = grid.boundingBox()
    low, high = np.array(tuple(box.minvec())), np.array(tuple(box.maxvec()))
    step = (high-low)/6
    if not np.all(step > 0):
        return dict(data, unavailable="empty_velocity_bounds")

    def velocity(pos):
        pos = tuple(pos.tolist())
        if "vel" in grids:
            return np.asarray(tuple(grid.sample(pos)))
        return np.asarray([grids[k].sample(pos) for k in components])

    v, div, curl = [], [], []
    for cell in np.indices((4, 4, 4)).reshape(3, -1).T:
        pos = low + (cell + 1.5)*step
        v.append(velocity(pos))
        jac = np.stack([(velocity(pos+d)-velocity(pos-d))/(2*s) for d, s in zip(np.diag(step), step)])
        div.append(np.trace(jac))
        curl.append(np.linalg.norm((jac[1,2]-jac[2,1], jac[2,0]-jac[0,2], jac[0,1]-jac[1,0])))
    if not all(np.isfinite(a).all() for a in (v, div, curl)):
        return dict(data, anomaly="nonfinite_velocity")
    return dict(data, velocity_mean=np.mean(v, axis=0).tolist(), mean_abs_divergence=float(np.mean(np.abs(div))),
                mean_curl_magnitude=float(np.mean(curl)), sample_spacing=step.tolist(), sampled=64)


CHECKS = {"particle_health": particles, "field_health": fields, "constraint_health": constraints}
GUIDES = {
    "particle_health": "Compare counts and age resets for emission, life, force, v, hits and spacing vs radius. Check FLIP reseeding and collision SDF before changing resolution.",
    "field_health": "Check available density, flame, temperature and collision bounds. Compare coarse divergence and curl with intended expansion and roll. Inspect source alignment.",
    "constraint_health": "Inspect RBD broken constraints, collision proxies and contact attributes separately. For Vellum check pair stretch, stiffness and substeps. Intentional breaks are possible.",
}
