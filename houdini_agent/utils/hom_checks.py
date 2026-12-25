"""Small host-side postconditions independent of a script's result and stdout."""
import math
import re

_FIELDS = {"node_path", "new_node", "node_type", "input_index", "source_path", "parm", "expected"}


def _path(s):
    return isinstance(s, str) and len(s) <= 256 and re.fullmatch(r"(/[\w-]+)+", s)


def _name(s):
    return isinstance(s, str) and len(s) <= 96 and re.fullmatch(r"[\w:.+-]+", s)


def validate(checks):
    if not isinstance(checks, list) or not 1 <= len(checks) <= 16:
        raise ValueError("Provide 1 to 16 hom_checks")
    for i, check in enumerate(checks):
        if (not isinstance(check, dict) or set(check) - _FIELDS
                or not _path(check.get("node_path"))
                or type(check.get("new_node", False)) is not bool
                or ("node_type" in check and not _name(check["node_type"]))
                or not (check.get("new_node") or {"node_type", "input_index", "parm"} & check.keys())
                or ("input_index" in check) != ("source_path" in check)
                or ("input_index" in check and (type(check["input_index"]) is not int
                    or not 0 <= check["input_index"] <= 255 or not _path(check["source_path"])))
                or ("parm" in check) != ("expected" in check)
                or ("parm" in check and (not _name(check["parm"])
                    or type(check["expected"]) not in (float, int) or not abs(check["expected"]) <= 2**53))):
            raise ValueError("Invalid hom_checks item %d" % i)


def preflight(hou, checks):
    validate(checks)
    for check in checks:
        if check.get("new_node") and hou.node(check["node_path"]) is not None:
            raise ValueError("Target already exists. Inspect before editing " + check["node_path"])


def readback(hou, checks):
    rows = []
    for check in checks:
        row = {"node_path": check["node_path"], "passed": False}
        rows.append(row)
        try:
            node = hou.node(check["node_path"])
            if node is None:
                row["reason"] = "missing_node"
                continue
            row["node_type"] = node.type().name()
            if "node_type" in check and row["node_type"] != check["node_type"]:
                row["reason"] = "wrong_type"
                continue
            if "input_index" in check:
                source = node.input(check["input_index"])
                row["source_path"] = source.path() if source else None
                if row["source_path"] != check["source_path"]:
                    row["reason"] = "wrong_input"
                    continue
            if "parm" in check:
                parm = node.parm(check["parm"])
                row["parm"] = check["parm"]
                if parm is None or parm.keyframes():
                    row["reason"] = "missing_or_driven_parameter"
                    continue
                value = float(parm.rawValue())
                if not math.isfinite(value):
                    row["reason"] = "nonfinite"
                    continue
                row["observed"] = value
                if not math.isclose(value, check["expected"], abs_tol=1e-7, rel_tol=1e-6):
                    row["reason"] = "wrong_value"
                    continue
            row["passed"] = True
        except Exception as exc:
            row["reason"] = type(exc).__name__
    return {"status": "verified" if all(r["passed"] for r in rows) else "mismatch",
            "scope": "declared_structure_and_static_values_only", "checks": rows}
