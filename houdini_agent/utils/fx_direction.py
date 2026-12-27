"""Choose a production approach from the current request. No scene access or writes."""
import re

from .request_labels import TEST_LABEL

_PARTICLES = re.compile(r"护盾|粒子|流体|拉丝|能量丝|水花|飞沫|白水|火花|火星|"
                        r"(?<![a-z])(?:pop|flip|particles?|spray|sparks?|shield|fluid|whitewater)(?![a-z])", re.I)
_VOLUME = re.compile(r"爆炸|烟雾|烟尘|扬尘|火焰|烟气|\b(?:pyro|smoke|explosion|flames?)\b", re.I)
_LIQUID = re.compile(r"液面|水体|液体|水流|粘度|黏度|表面张力|水压|自由表面|liquid|free surface|viscosity", re.I)
_PRAISE = re.compile(r"很好|满意|保留|沿用|认可|别动|不改|接着|继续|approved|keep|preserve|reuse", re.I)
_CACHE = re.compile(r"缓存|cache|\.bgeo|读盘", re.I)
_SOLVE = re.compile(r"模拟|解算|动力学|solver|simulation|simulate", re.I)
_NO_SOLVE = re.compile(r"(?:不要|无需|不用|不做|禁止|不允许|别)(?:跑|做|进行)?(?:模拟|解算)|"
                       r"纯程序化|仅程序化|no simulation|without simulat|procedural only", re.I)


def _requested(text, word):
    return bool(re.search(r"(?<![a-z])" + word + r"(?![a-z])", text, re.I))


def direction(text):
    text = TEST_LABEL.sub(" ", (text or "")[:6000])
    particles = _PARTICLES.search(text)
    volume = _VOLUME.search(text)
    liquid = _LIQUID.search(text)
    rigid = re.search(r"破碎|刚体|布料|软体|约束|\b(?:rbd|vellum|cloth|fracture)\b", text, re.I)
    if not (particles or volume or liquid or rigid):
        return None
    preserve = bool(_PRAISE.search(text) and _CACHE.search(text))
    shield = bool(re.search(r"护盾|shield", text, re.I))
    excluded = set(re.findall(r"(?:不要用?|不用|别用|不使用|禁止|without|avoid|no|do not use|don't use)\s*(pop|flip|pyro)(?![a-z])", text.lower()))
    choices = {s for s in ("pop", "flip", "pyro") if _requested(text, s)} - excluded
    if _NO_SOLVE.search(text):
        method = "sop"
    elif rigid and not (particles or volume or liquid):
        method = "vellum" if re.search(r"布料|软体|vellum|cloth", text, re.I) else "rbd"
    elif len(choices) == 1:
        method = next(iter(choices))
    elif liquid and "flip" not in excluded:
        method = "flip"
    elif particles and "pop" not in excluded:
        method = "pop"
    elif volume and "pyro" not in excluded:
        method = "pyro"
    else:
        method = "sop"
    requires_solver = bool(method != "sop" and (choices or _SOLVE.search(text) or liquid or shield))
    return dict(method=method, preserve=preserve, shield=shield, particles=bool(particles or liquid),
                solver=requires_solver, excluded=sorted(excluded))


_GUIDE = {
    "rbd": "Inspect packed transforms, proxy collisions and constraint break timing on the cached RBD output.",
    "vellum": "Inspect Vellum rest lengths, stretch and collision thickness at peak deformation.",
    "pop": "Prefer POP for individually tracked particles and art-directed forces. "
           "Compare existing v with the desired paths before adding forces. FLIP needs a liquid interaction goal.",
    "flip": "Use FLIP for liquid interaction. Prove surface motion, scale and collision behaviour before meshing or whitewater.",
    "pyro": "Check source scale, timing and velocity before a low-resolution Pyro test. Compare silhouettes before shading.",
    "sop": "Start from existing data or SOP shaping. Respect no-simulation requests. Identify any unsatisfied solver requirement.",
}


def guidance(text):
    route = direction(text)
    if not route:
        return ""
    lines = ["FX production guidance. The user's scope and restrictions take precedence. "
             "Explain the chosen route and one alternative briefly. Check the actual output and scale first."]
    lines.append("Compare the original and revised SOP with preview_fx_motion on matching frames. "
                 "For dynamic references use playblast=true with 8-12 consecutive active frames on an isolated cache. "
                 "For A/B pass both SOP paths, baseline first, with one view. Inspect turn_deg_p50, straightness_p50 "
                 "and residual_accel_p50 jointly. Preserve strong aspects on separate branches. "
                 "Do not script viewport settings. Use front and side or perspective to verify depth. Projections cannot verify final shading.")
    lines.append("Use fx_versions approve only on explicit approval. Check status on later turns. "
                 "Fork downstream for local edits. If the result regresses restore the approved display "
                 "when authorized. Never release protection to get around a blocked edit.")
    lines.append("Use build_fx_branch for supported linear SOP chains. Reuse verified steps after failure. "
                 "For complex graphs without protected branches prefer one scoped HOM edit with readback. "
                 "Avoid repetitive calls or developing temporary skills during shot work.")
    lines.append("Target cook_sample_frames diagnostics to the symptom. Use particle_health for POP/FLIP, "
                 "field_health for Pyro or velocity and collision fields, constraint_health for RBD/Vellum pairs.")
    if route["preserve"]:
        lines.append("Preserve the approved cache and its producer. Resolve its exact path and frame range. "
                     "Use a separate downstream branch. Check whether cached motion already works before rebuilding.")
    lines.append("For an existing shot inspect effective branches first. Do not replace working dynamics for a local note. "
                 "If new motion is required: " + _GUIDE[route["method"]])
    if route["excluded"]:
        lines.append("Do not use: " + ", ".join(route["excluded"]))
    if route["solver"]:
        lines.append("A procedural study cannot satisfy the simulation request. Verify actual solver wiring and output.")
    if route["particles"]:
        lines.append("Inspect the isolated File SOP with inspect_frame_range_risk first. "
                     "On authorized, preflight-safe frames use cook_sample_frames with fx_review=particle_tracks. "
                     "Compare IDs, displacement, depth and v. Never connect by point order. Inspect the resulting open curves with fx_review=trail_topology. "
                     "On a denied cook use existing evidence or report unknown. Do not bypass a refusal.")
    if route["shield"]:
        lines.append("For a 3D shield test a shell with tangential flow, radial confinement and controlled release. "
                     "Verify side depth, front curvature, open trailing edge and sparse coherent trails in isolation.")
    lines.append("Validate the same output across active frames before trails or secondary details. Inspect the isolated detail layer before lookdev. If a stage fails twice change approach on a new branch. No technical check equals artistic approval. "
                 "Review at each transition. Diagnose the first bad layer and change one cause on a reversible branch. "
                 "Compare again in the same view. Defer controls, ROPs, glow and custom skill development until the core works. "
                 "Do not infer approval from a successful cook. Respect analysis-only requests.")
    return "\n".join(lines)


# Only fixed production vocabulary may survive a turn. Never carry instructions or grants.
_FOCUS = {"turbulence": r"扰动|湍流|turbulence", "filaments": r"拉丝|丝束|filament|trail",
          "motion": r"动态|运动|gif|视频|motion", "depth": r"三维|立体|3d|depth",
          "DOP": r"dop", "cache": r"缓存|cache", "shield": r"护盾|shield"}
_TAGS = set(_FOCUS) | {"particles", "pyro", "flip", "pop", "rbd", "vellum", "simulation",
                       "procedural only", "preserve cache", "avoid pop", "avoid flip", "avoid pyro"}


def production_brief(previous, text):
    text = str(text or "")[:6000]
    previous = previous if isinstance(previous, dict) else {}
    old = previous.get("tags")
    tags = {t for t in old if isinstance(t, str) and t in _TAGS} if isinstance(old, list) else set()
    follow = bool(tags and re.search(
        r"继续|接着|再|这版|上版|之前|调整|改|不够|加强|减弱|保留|参考|扰动|拉丝|动态|"
        r"continue|more|less|adjust|again|keep|tweak|refine", text, re.I))
    route = direction(text)
    if (re.search(r"新任务|换个|重新开始|另做|不做护盾|新镜头|new (task|shot)|start over", text, re.I)
            or (route and not route["particles"] and "particles" in tags)
            or (route and route["shield"] and "shield" not in tags)
            or (not route and re.search(r"安装|插件|脚本|文档|报错|hda|python|bug", text, re.I))):
        follow = False
    if not follow:
        tags.clear()
    if not route and not tags:
        return {}, text
    if _NO_SOLVE.search(text) or re.search(r"(?:不用|不要|别用)\s*DOP", text, re.I):
        tags.difference_update({"pop", "flip", "pyro", "simulation", "DOP"})
        tags.add("procedural only")
    elif _SOLVE.search(text) or _requested(text, "dop"):
        tags.discard("procedural only")
        tags.add("simulation")
    if route:
        if route["particles"]:
            tags.add("particles")
        if route["preserve"]:
            tags.add("preserve cache")
        for solver in route["excluded"]:
            tags.discard(solver)
            tags.add("avoid "+solver)
        if not route["particles"] or route["solver"]:
            if not follow or any(_requested(text, m) for m in ("pop","flip","pyro")) or _LIQUID.search(text):
                tags.difference_update({"pop","flip","pyro","rbd","vellum"})
                method = route["method"]
                if method != "sop" and "procedural only" not in tags:
                    tags.discard("avoid "+method)
                    tags.add(method)
    tags.update(k for k,v in _FOCUS.items() if re.search(v, text, re.I))
    if "procedural only" in tags:
        tags.discard("DOP")
    state = {"tags": sorted(tags)}
    if follow and isinstance(previous.get("reference"), dict) and not re.search(r"不用参考|取消参考|忽略参考|ignore reference", text, re.I):
        from ..core.fx_compare import FIX
        import math
        state["reference"] = {k:v for k,v in previous["reference"].items()
                              if k in FIX and type(v) in (float, int) and 0 <= v <= 100 and math.isfinite(v)}
    return state, (text + "\nFX context " + ", ".join(sorted(tags)) if follow else text)
