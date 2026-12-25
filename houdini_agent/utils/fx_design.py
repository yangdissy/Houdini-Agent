"""Small deterministic, editable FX studies. No file writes or dynamics cache."""
import json
import math
import re

# label, default, strict bounds. Endpoints are shared by SOP UI and tool validation.
CONTROLS = {
    "start": ("Start Frame", 1, -100000, 100000),
    "duration": ("Duration (frames)", 48, 4, 600),
    "radius": ("Effect Radius", 2, .1, 30),
    "impact": ("Initial Impact", 1, .2, 2),
    "lift": ("Rise", 1, 0, 2),
    "density": ("Smoke Density", 1, .05, 4),
    "roll": ("Large Billows", .5, 0, 2),
    "detail": ("Edge Breakup", .4, 0, 1),
    "drift": ("X Drift (radii)", 0, -2, 2),
    "decay": ("Tail Fade", 1, .2, 3),
    "flame_life": ("Flame Life (fraction)", .42, .03, 1),
    "seed": ("Variation Seed", 7, 0, 9999),
}
STYLES = {"base": {}, "impact": {"impact": 1.5, "lift": 1.2},
          "heavy": {"lift": .55, "density": 1.7, "decay": .6},
          "rolling": {"roll": 1.25, "detail": .75}}
EFFECTS = {"explosion": 0, "smoke": 1, "dust": 2, "spray": 3, "sparks": 4}
MARKER = "houdini_agent.fx.v1"
# A detail wrangle on an empty input. Stable IDs keep the same trajectories across frames.
SOURCE = r"""
int mode = chi("fxmode");
float t = (@Frame - chf("start")) / chf("duration");
if (t == 0) t = min(.035, .5 / chf("duration"));
if (t < 0 || t >= 1) return;
float rad = chf("radius");
float impulse = chf("impact");
float lift = chf("lift");
float rough = chf("detail");
float roll = chf("roll");
float drift = chf("drift");
float fade = chf("decay");
int seed = chi("seed");
int n = mode == 0 ? 2400 : 1800;
for (int i = 0; i < n; ++i) {
    int layer = mode == 0 ? (i < 1350 ? 0 : (i < 1900 ? 1 : 2)) : (mode == 3 ? 3 : (mode == 4 ? 2 : 0));
    float id = i + 3721.0*seed;
    float u = rand(id + .125);
    float v = rand(id + .25);
    float w = rand(id + .5);
    float a = 6.283185 * u;
    float age = t - (mode == 1 ? .65 : .065) * w;
    if (age < 0) continue;
    float span = layer == 1 ? chf("flame_life") : (layer >= 2 ? .55+.45*v : 1.0);
    if (age >= span) continue;
    float life = age/span;
    float ramp = smooth(0.0, .05, age) * pow(max(0.0, 1.0-life), fade);
    float height = 2*v - 1;
    float r = sqrt(max(0.0, 1-height*height));
    vector dir = set(cos(a)*r, height, sin(a)*r);
    float expansion = (1-exp(-age*5*impulse)) * (.36+.64*pow(w,.4));
    vector p = dir * expansion;
    float size = .085 + .1*w;
    if (layer >= 2) {
        float speed = (.35+.9*w)*impulse;
        float up = layer == 3 ? 2.6 : 2.0;
        p = set(cos(a), 0, sin(a))*age*speed*1.7;
        p.y = (up+v*1.6)*lift*age - 4.0*age*age;
        if (p.y < 0) continue;
        size = (layer == 3 ? .015 : .006) * (.5+v);
    } else {
        if (mode == 1) p *= .28 + age*.34;
        if (mode == 2) p.y *= .12;
        p.y += age * lift * (mode == 2 ? .18 : (mode == 1 ? 2.6 : 1.3));
        vector field = p*2.6 + set(0, -age, seed*.4);
        p += (vector(noise(field)) - .5) * roll * .75 * expansion;
        p += dir * rough * .13 * sin(a*9 + 5*age + 7*v) * expansion;
        p.y = max(p.y, .035);
        size *= .55+expansion;
    }
    p.x += age * drift;
    int pt = addpoint(0, p * rad);
    string kind = layer == 0 ? "smoke" : (layer == 1 ? "flame" : (layer == 2 ? "sparks" : "spray"));
    vector tint = layer == 0 ? set(.46,.43,.40) : (layer == 3 ? set(.45,.8,1) : set(1,.36,.05));
    setpointattrib(0, "id", pt, i);
    setpointattrib(0, "Cd", pt, tint);
    setpointattrib(0, "pscale", pt, rad*size);
    setpointattrib(0, "density", pt, layer == 0 ? chf("density")*ramp : 0.0);
    setpointattrib(0, "flame", pt, layer == 1 ? 3.0*ramp : 0.0);
    setpointattrib(0, "Alpha", pt, ramp);
    setpointgroup(0, kind, pt, 1);
    setpointgroup(0, layer < 2 ? "cloud" : "ballistic", pt, 1);
}
"""


def _values(raw, schema=CONTROLS):
    if not isinstance(raw, dict) or not raw.keys() <= schema.keys():
        raise ValueError("Unknown FX controls")
    for k, v in raw.items():
        _, _, low, high = schema[k]
        if type(v) not in (int, float) or not math.isfinite(v) or not low <= v <= high:
            raise ValueError("%s must be in [%s, %s]" % (k, low, high))
        if k == "seed" and int(v) != v:
            raise ValueError("seed must be an integer")
    return {k: int(v) if k == "seed" else v for k, v in raw.items()}


def _spares(hou, node, controls, schema):
    group = node.parmTemplateGroup()
    for key, value in controls.items():
        label, _, low, high = schema[key]
        template = hou.IntParmTemplate if key in {"seed", "fxmode"} else hou.FloatParmTemplate
        group.append(template(key, label, 1, default_value=(value,), min=low, max=high,
                              min_is_strict=True, max_is_strict=True))
    node.setParmTemplateGroup(group)
    for key, value in controls.items():
        node.parm(key).set(value)


def _sop(parent, op, name, upstream=None, **values):
    node = parent.createNode(op, name)
    try:
        for key, value in values.items():
            node.parm(key).set(value)
        if upstream is not None:
            node.setInput(0, upstream)
    except Exception:
        node.destroy()
        raise
    return node


def _outputs(geo, points, effect):
    source = _sop(geo, "null", "OUT_POINTS", points)
    result = source
    if effect not in ("sparks", "spray"):
        cloud = _sop(geo, "blast", "CLOUD", source, group="cloud", grouptype="points", negate=1)
        volume = _sop(geo, "volumerasterizeattributes", "DENSITY_FLAME", cloud, attributes="density flame")
        volume.parm("voxelsize").setExpression('ch("../FX_CTRL/radius") / 24')
        result = volume
        if effect == "explosion":
            sparks = _sop(geo, "blast", "SPARKS", source, group="ballistic", grouptype="points", negate=1)
            result = _sop(geo, "merge", "COMBINE", volume)
            result.setInput(1, sparks)
    out = _sop(geo, "null", "OUT_FX", result)
    out.setDisplayFlag(True)
    out.setRenderFlag(True)
    geo.layoutChildren()
    return out


def _build(hou, geo, design):
    effect = design["effect"]
    ctrl = _sop(geo, "attribwrangle", "FX_CTRL", **{"class": "detail", "snippet": SOURCE})
    schema = dict(CONTROLS, fxmode=("Effect Type", 0, 0, 4))
    _spares(hou, ctrl, dict(design["controls"], fxmode=EFFECTS[effect]), schema)
    points = ctrl
    from .fx_revision import append_revision
    for index, note in enumerate(design.get("revisions", []), 1):
        points = append_revision(hou, geo, points, note, index)
    out = _outputs(geo, points, effect)
    geo.setUserData(MARKER, json.dumps(design, ensure_ascii=False))
    return {"node_path": geo.path(), "controls_path": ctrl.path(), "output": out.path(),
            "points": geo.node("OUT_POINTS").path(), "design": design}


def _constant(node, name):
    parm = node.parm(name)
    if not parm or parm.keyframes():
        raise ValueError("Missing or driven control: " + name)
    return parm.rawValue()


def _check_wrangle(node, source, run_class, inputs):
    if (node is None or node.type().nameComponents()[2] != "attribwrangle" or
            node.isBypassed() or node.isHardLocked() or tuple(node.inputs()) != inputs or
            _constant(node, "class") != run_class or _constant(node, "snippet") != source):
        raise ValueError("FX branch changed. Inspect the network first.")


def current_design(hou, path):
    if not isinstance(path, str) or not re.fullmatch(r"/obj/[A-Za-z0-9_]+", path):
        raise ValueError("Expected a generated /obj geometry object")
    geo = hou.node(path)
    if geo is None or not geo.userData(MARKER):
        raise ValueError("Not a generated FX study")
    design = json.loads(geo.userData(MARKER))
    if not isinstance(design, dict) or set(design) - {"effect", "style", "controls", "based_on", "revisions"}:
        raise ValueError("Invalid FX metadata")
    node = geo.node("FX_CTRL")
    _check_wrangle(node, SOURCE, "detail", ())
    if int(_constant(node, "fxmode")) != EFFECTS[design["effect"]]:
        raise ValueError("Effect type changed")
    controls = {key: float(_constant(node, key)) for key in CONTROLS}
    design["controls"] = _values(controls)
    from .fx_revision import read_revisions
    points = read_revisions(geo, design, node)
    out = geo.node("OUT_POINTS")
    if not out or out.inputs() != (points,):
        raise ValueError("Point output changed")
    return design, points


def _designs(hou, args):
    base = args.get("base_path")
    if base:
        initial, _ = current_design(hou, base)
        effect = initial["effect"]
        if args.get("effect", effect) != effect:
            raise ValueError("Cannot change the source effect")
    else:
        effect = args.get("effect")
        if effect not in EFFECTS:
            raise ValueError("Specify explosion, smoke, dust, spray or sparks")
        controls = {k: v[1] for k, v in CONTROLS.items()}
        controls["start"] = hou.frame()
        initial = dict(effect=effect, controls=controls)
    reference = args.get("reference_timing")
    if reference is not None:
        if not isinstance(reference, dict) or not reference.keys() <= {"duration_seconds", "flame_seconds"}:
            raise ValueError("Invalid reference timing")
        seconds = reference["duration_seconds"]
        if type(seconds) not in (int, float) or not .01 <= seconds <= 120:
            raise ValueError("Invalid reference duration")
        fps = hou.fps()
        initial["controls"]["duration"] = round(fps * seconds)
        if "flame_seconds" in reference:
            flame = reference["flame_seconds"]
            if effect != "explosion" or type(flame) not in (int, float) or not 0 < flame <= seconds:
                raise ValueError("Invalid flame timing")
            initial["controls"]["flame_life"] = flame / seconds
        _values(initial["controls"])
    variants = args.get("versions", [{"style": "base"}])
    if not isinstance(variants, list) or not 1 <= len(variants) <= 3:
        raise ValueError("Choose one to three versions")
    result = []
    for variant in variants:
        if not isinstance(variant, dict) or not variant.keys() <= {"style", "controls"}:
            raise ValueError("Invalid version specification")
        style = variant.get("style", "base")
        if reference is not None and any(
                set(item.get("controls", {})).intersection({"duration", "flame_life"})
                for item in (args, variant)):
            raise ValueError("Choose reference timing or explicit frame controls, not both")
        values = dict(initial["controls"])
        values.update(STYLES[style])
        values.update(_values(args.get("controls", {})))
        values.update(_values(variant.get("controls", {})))
        if any(v["controls"] == values for v in result):
            raise ValueError("Duplicate versions. Vary at least one control.")
        result.append(dict(initial, controls=_values(values), style=style, based_on=base))
    return result


def build(hou, args):
    created = []
    try:
        designs = _designs(hou, args)
        obj = hou.node("/obj")
        results = []
        for index, design in enumerate(designs):
            geo = obj.createNode("geo", "FX_%s_%s" % (design["effect"], design["style"]))
            created.append(geo)
            geo.setDisplayFlag(False)
            results.append(_build(hou, geo, design))
            geo.moveToGoodPosition()
        if not args.get("base_path"):
            created[0].setDisplayFlag(True)
        report = {"versions": results, "visible": None if args.get("base_path") else created[0].path(), "method": "procedural SOP",
                  "review": "Manual mode may show stale geometry. Verify OUT_FX at active frames. No simulation, disk cache or visual approval."}
        return {"success": True, "data": report, "result": json.dumps(report, ensure_ascii=False),
                "scene_changed": True, "verification": {"created_paths": [g.path() for g in created]}}
    except Exception as exc:
        remaining = []
        for geo in reversed(created):
            path = geo.path()
            try:
                geo.destroy()
            except Exception:
                remaining.append(path)
        return {"success": False, "error": str(exc), "scene_changed": bool(remaining),
                "partial": bool(remaining), "remaining_paths": remaining}
