"""Scoped director notes. Keep the original graph and every prior look intact."""
import json
import re

from .artist_intent import elements, parse_feedback
from .fx_design import MARKER, _build, _check_wrangle, _constant, _sop, _spares, _values, current_design

FIELDS = {
    "from_frame": ("First Frame", 1, -101000, 101000),
    "to_frame": ("Last Frame", 48, -101000, 101000),
    "blend_frames": ("Ease In / Out (frames)", 0, 0, 100),
    "offset_x": ("Local X Offset", 0, -30, 30),
    "offset_y": ("Local Y Offset", 0, -30, 30),
    "spread": ("Horizontal Scale About Origin", 1, .25, 2),
    "gain": ("Layer Strength", 1, .1, 3),
    "boundary": ("Region Boundary", 0, -1000, 1000),
    "softness": ("Spatial Feather", .1, .001, 10),
}
REGIONS = {"all": "1.0", "right": "smooth(edge, edge+soft, @P.x)",
           "left": "1-smooth(edge-soft, edge, @P.x)", "ground": "1-smooth(edge-soft, edge, @P.y)"}
LAYERS = {"explosion": ("smoke", "flame", "sparks"), "smoke": ("smoke",),
          "dust": ("smoke",), "sparks": ("sparks",), "spray": ("spray",)}
STRENGTH = {"smoke": "density", "flame": "flame", "sparks": "Alpha", "spray": "Alpha"}


def _source(layer, region):
    return r"""
float first = chf("from_frame");
float last = chf("to_frame");
if (@Frame < first || @Frame > last) return;
float ease = chf("blend_frames");
float edge = chf("boundary");
float soft = chf("softness");
float w = REGION;
if (ease > 0) w *= smooth(first, first+ease, @Frame) * (1-smooth(last-ease, last, @Frame));
if (w <= 0) return;
float factor = lerp(1.0, chf("spread"), w);
@P.x *= factor;
@P.z *= factor;
@P += w * set(chf("offset_x"), chf("offset_y"), 0.0);
""".replace("REGION", REGIONS[region]) + (
        "f@%s *= lerp(1.0, chf(\"gain\"), w);" % STRENGTH[layer] if layer in STRENGTH else "")


def _half(text):
    if re.search(r"前半段|first half", text, re.I):
        return 1
    if re.search(r"后半段|second half", text, re.I):
        return 2
    return 0


def _validate(note, allowed, parsed=None, timed=False):
    if not isinstance(note, dict) or note.keys() - (set(FIELDS) | {"layer", "region"}):
        raise ValueError("Unexpected revision fields")
    layer = note["layer"]
    region = note.get("region", "all")
    if layer not in allowed or region not in REGIONS:
        raise ValueError("Unknown layer or local region")
    values = {k: note.get(k, v[1]) for k, v in FIELDS.items()}
    _values(values, FIELDS)
    if not {"from_frame", "to_frame"} <= note.keys() or values["to_frame"]-values["from_frame"] < 2*values["blend_frames"]:
        raise ValueError("Specify an ordered frame window long enough for both ramps")
    move = values["offset_x"] or values["offset_y"] or values["spread"] != 1
    if not move and values["gain"] == 1:
        raise ValueError("Empty adjustment")
    if parsed:
        for keep in parsed["preserve"]:
            if keep["elements"] and layer not in keep["elements"]:
                continue
            if timed and _half(keep["text"]):
                continue  # _check_time validates the entire protected interval below.
            goals = set(keep["goals"])
            if ((not goals and keep["elements"]) or
                    (move and goals & {"extent", "shape", "direction"}) or
                    (values["gain"] != 1 and goals & {"density", "decay"})):
                raise ValueError("Adjustment conflicts with a preserved element or property")
    return dict(values, layer=layer, region=region)


def append_revision(hou, geo, upstream, note, index, group=None):
    layer, region = note["layer"], note["region"]
    node = _sop(geo, "attribwrangle", "NOTE_%02d_%s" % (index, layer), upstream,
                **{"class": "point", "group": group or layer,
                   "snippet": _source(None if group else layer, region)})
    try:
        _spares(hou, node, {k: note[k] for k in FIELDS}, FIELDS)
    except Exception:
        node.destroy()
        raise
    return node


def read_revisions(geo, design, node):
    notes = design.get("revisions", [])
    if not isinstance(notes, list) or len(notes) > 8:
        raise ValueError("Invalid revision chain")
    for index, note in enumerate(notes, 1):
        layer = note["layer"]
        if layer not in LAYERS[design["effect"]]:
            raise ValueError("Unexpected layer")
        step = geo.node("NOTE_%02d_%s" % (index, layer))
        _check_wrangle(step, _source(layer, note["region"]), "point", (node,))
        if _constant(step, "group") != layer:
            raise ValueError("Revision mask changed")
        note.update({key: float(_constant(step, key)) for key in FIELDS})
        _validate(note, LAYERS[design["effect"]])
        node = step
    return node


def _check_time(notes, parsed, controls):
    midpoint = controls["start"] + controls["duration"] / 2
    end = controls["start"] + controls["duration"]
    for note in notes:
        first, last = note["from_frame"], note["to_frame"]
        if last < controls["start"] or first >= end:
            raise ValueError("Revision falls outside the effect")
        for item in parsed["preserve"]:
            if item["elements"] and note["layer"] not in item["elements"]:
                continue
            half = _half(item["text"])
            if (half == 1 and first < midpoint) or (half == 2 and last >= midpoint):
                raise ValueError("Revision overlaps protected timing")


def revise(hou, args):
    created = []
    try:
        path, text, edits = args["node_path"], args["feedback"], args["edits"]
        if not isinstance(text, str) or not text.strip() or len(text) > 2000:
            raise ValueError("Provide the original director notes")
        if not isinstance(edits, list) or not 1 <= len(edits) <= 4:
            raise ValueError("Use one to four scoped edits")
        parsed = parse_feedback(text)
        node = hou.node(path) if isinstance(path, str) and path.startswith("/obj/") else None
        if node is None:
            raise ValueError("Specify a valid FX object or point SOP")
        if node.userData(MARKER):
            design, _ = current_design(hou, path)
            notes = [_validate(n, LAYERS[design["effect"]], parsed, timed=True) for n in edits]
            _check_time(notes, parsed, design["controls"])
            combined = design.get("revisions", []) + notes
            if len(combined) > 8:
                raise ValueError("Limit of eight revision steps per study")
            design.update(revisions=combined, based_on=path)
            branch = hou.node("/obj").createNode("geo", "FX_%s_revision" % design["effect"])
            created.append(branch)
            branch.setDisplayFlag(False)
            result = _build(hou, branch, design)
            branch.moveToGoodPosition()
        else:
            # Independent side branch only. Never replace a display flag, input or a cache.
            group = args.get("point_group", "")
            if (node.type().category() != hou.sopNodeTypeCategory() or node.isInsideLockedHDA()
                    or node.isBypassed() or not re.fullmatch(r"[A-Za-z_]\w{0,63}", group)):
                raise ValueError("Select a confirmed point SOP and one explicit point group")
            notes = [_validate(n, STRENGTH, parsed) for n in edits]
            if any(n["gain"] != 1 for n in notes) or len({n["layer"] for n in notes}) > 1:
                raise ValueError("Existing point branches support one layer and position edits only")
            hints = set(elements(group, node=True))
            if hints and hints != {notes[0]["layer"]}:
                raise ValueError("Point group appears to represent another layer")
            if node.needsToCook():
                raise ValueError("Inspect a cooked point SOP first")
            geometry = node.geometry()
            if geometry is None or geometry.intrinsicValue("pointcount") > 500000:
                raise ValueError("Use a cooked proxy with at most 500000 points")
            mask = geometry.findPointGroup(group)
            if not mask or geometry.intrinsicValue("primitivecount") or not mask.points():
                raise ValueError("Expected a nonempty group on point-only geometry")
            branch = node
            for index, note in enumerate(notes, 1):
                branch = append_revision(hou, node.parent(), branch, note, index, group)
                created.append(branch)
                branch.moveToGoodPosition()
            result = {"node_path": branch.path(), "point_group": group, "review": "disconnected from shot output"}
        result.update(original=path, edits=notes, notes=parsed, status="pending_visual_review")
        return {"success": True, "scene_changed": True, "result": json.dumps(result, ensure_ascii=False),
                "data": result, "verification": {"created_paths": [n.path() for n in created]}}
    except Exception as exc:
        remaining = []
        for node in reversed(created):
            path = node.path()
            try:
                node.destroy()
            except Exception:
                remaining.append(path)
        return {"success": False, "error": str(exc), "scene_changed": bool(remaining),
                "partial": bool(remaining), "remaining_paths": remaining}
