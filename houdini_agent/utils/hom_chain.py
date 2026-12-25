"""Bounded SOP experiments. The worker never executes model-supplied Python."""
import inspect
import re

_OPTIONS = {"box": {}, "grid": {"rows": (2, 256), "cols": (2, 256)},
            "xform": {"scale": (0.01, 10), "tx": (-100, 100), "ty": (-100, 100), "tz": (-100, 100)},
            "null": {}}


def validate(args):
    if set(args) - {"fixture", "steps", "target_points"} or args.get("fixture") != "hom_chain":
        raise ValueError("Unexpected fixture arguments")
    steps = args.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 8:
        raise ValueError("Expected 1 to 8 steps")
    names = set()
    for index, step in enumerate(steps):
        if not isinstance(step, dict) or set(step) - {"name", "kind", "parms"}:
            raise ValueError("Invalid SOP step")
        kind, name, parms = step.get("kind"), step.get("name"), step.get("parms", {})
        if (kind not in (("grid", "box") if not index else ("xform", "null"))
                or not isinstance(name, str) or not re.fullmatch("[A-Za-z_][A-Za-z0-9_]{0,31}", name)
                or name in names or not isinstance(parms, dict)):
            raise ValueError("Invalid name or SOP order at step %d" % (index + 1))
        names.add(name)
        options = _OPTIONS[kind]
        if kind == "grid" and set(parms) != set(options):
            raise ValueError("Specify grid rows and cols")
        for key, value in parms.items():
            if (key not in options or type(value) not in (int, float)
                    or (kind == "grid" and type(value) is not int)
                    or not options[key][0] <= value <= options[key][1]):
                raise ValueError("Unsupported parameter or value at step %d" % (index + 1))
    if "target_points" in args and (type(args["target_points"]) is not int or not 1 <= args["target_points"] <= 65536):
        raise ValueError("Invalid point target")


def build_chain(parent, steps):
    if parent is None or not parent.isEditable() or parent.childTypeCategory().name() != "Sop":
        raise ValueError("Expected an editable SOP network")
    for step in steps:
        if parent.node(step["name"]) is not None:
            raise ValueError("Node already exists " + step["name"])
    nodes = []
    for step in steps:
        node = parent.createNode(step["kind"], step["name"], exact_type_name=True)
        if node.name() != step["name"]:
            raise ValueError("Unexpected node name")
        node.setParms(step.get("parms", {}))
        if nodes:
            node.setInput(0, nodes[-1])
        nodes.append(node)
    return nodes


def script():
    # Same implementation that was tested in hython. No user text in the code.
    return (inspect.getsource(build_chain) +
            '\nnodes = build_chain(hou.node(inputs["parent_path"]), inputs["steps"])\n'
            'result = {"paths": [node.path() for node in nodes]}')


def run(hou, args):
    validate(args)
    steps = [dict(step, parms=dict(step.get("parms", {}))) for step in args["steps"]]
    parent = hou.node("/obj").createNode("geo")
    nodes = build_chain(parent, steps)
    target = args.get("target_points")
    attempts = []
    for attempt in range(2):
        out = nodes[-1]
        out.cook(force=True)
        if out.errors() or any(n.errors() for n in nodes):
            raise RuntimeError("Synthetic chain cook failed")
        count = int(out.geometry().intrinsicValue("pointcount"))
        attempts.append({"points": count, "rows": steps[0]["parms"].get("rows")})
        if target is None or target == count or attempt or steps[0]["kind"] != "grid":
            break
        rows, remainder = divmod(target, steps[0]["parms"]["cols"])
        if remainder or not 2 <= rows <= 256:
            break
        nodes[0].parm("rows").set(rows)
        steps[0]["parms"]["rows"] = rows
    return {"steps": steps, "attempts": attempts, "target_points": target,
            "target_met": target is None or target == count}
