"""Bounded, read-only SOP inspection. Collect clues, never cook or evaluate channels."""
from collections import deque
import json
import math
import re

from .artist_intent import elements, matching_goals, parse_feedback

_MAX_NODES = 64
_MAX_PARMS = 4096
_MAX_CONTROLS = 12


def _static(parm):
    if parm is None or parm.keyframes():
        return None
    return parm.rawValue().strip()


def _resolve(hou, path, kind):
    if path:
        if not isinstance(path, str) or not path.startswith("/"):
            raise ValueError("请提供绝对节点路径")
        node = hou.node(path)
    else:
        selected = hou.selectedNodes()
        if len(selected) != 1:
            raise ValueError("请指定输出路径，或只选一个 SOP 或几何对象")
        node = selected[0]
    if node is None:
        raise ValueError("找不到指定节点")
    if node.type().category() == hou.objNodeTypeCategory():
        node = node.renderNode() if kind == "render" else node.displayNode()
    if node is None or node.type().category() != hou.sopNodeTypeCategory():
        raise ValueError("目标需要有有效的 SOP 输出")
    return node


def _routes(node, op, row):
    """Keep connector indices including holes. Never assume a dynamic switch selects input 0."""
    if node.isHardLocked():
        row["stop"] = "locked_geometry"
        return []
    bypass = node.isBypassed()
    if not bypass:
        if op == "filecache":
            state = _static(node.parm("loadfromdisk"))
            if state not in ("0", "off"):
                row["stop"] = "disk_cache" if state in ("1", "on") else "unknown_cache_mode"
                return []
            row["cache"] = "live_check_recache_before_edit"
        elif op == "file":
            mode = _static(node.parm("filemode"))
            row["stop"] = "disk_file" if mode == "read" else "check_file_mode"
            return []
        elif op in ("object_merge", "dopimport", "dopio", "stash", "cache", "timeshiftcache"):
            row["stop"] = "external_or_stored_source"
            return []
        elif op.startswith("switch") and op != "switch":
            row["stop"] = "unsupported_switch"
            return []
    inputs = {c.inputIndex(): c.inputNode() for c in node.inputConnections()}
    if bypass:
        row["bypassed"] = True
        if len(inputs) != 1 or inputs.get(0) is None:
            row["stop"] = "unknown_bypass"
            return []
    elif op == "switch":
        raw = _static(node.parm("input"))
        if not raw or not re.fullmatch(r"[0-9]{1,6}", raw):
            row["stop"] = "dynamic_switch"
            return []
        index = int(raw)
        row["chosen_input"] = index
        if inputs.get(index) is None:
            row["stop"] = "missing_switch_input"
            return []
        return [(index, inputs[index])]
    return [(i, n) for i, n in inputs.items() if n is not None]


def _control(node, parm, goals, warnings):
    name = parm.name()
    template = parm.parmTemplate()
    matches = matching_goals(goals, name, template.label())
    if not matches or template.type().name() not in ("Float", "Int"):
        return None
    item = {"node": node.path(), "parm": name, "goals": matches, "checks": list(warnings)}
    if parm.isLocked() or node.isInsideLockedHDA():
        item["checks"].append("locked")
    # UI disabled flags can be stale in Manual mode. Check common solver toggles
    # directly without updateParmStates(), which could run expressions.
    toggle = node.parm("enable_" + name)
    if toggle is None and name.startswith("turbulence_"):
        toggle = node.parm("enable_turbulence")
    if toggle is not None and _static(toggle) not in ("1", "on"):
        item["checks"].append("verify_enable_toggle")
    if parm.isDisabled():
        item["checks"].append("disabled")
    if parm.keyframes():
        item["checks"].append("driven")
        # Only disclose simple channel paths. Don't evaluate Python, HScript or frame expressions.
        ref = re.fullmatch(r"""\s*ch[fiu]?\(\s*["']([./\w-]+)["']\s*\)\s*""", parm.rawValue())
        if ref:
            source = node.parm(ref.group(1))
            if source is not None:
                item["reference"] = source.path()
                item["checks"].append("verify_source_scope")
    else:
        try:
            value = float(parm.rawValue())
            if math.isfinite(value):
                item["value"] = value
            else:
                item["checks"].append("unknown_value")
        except ValueError:
            item["checks"].append("unknown_value")
    return item


def _trace(root, notes):
    changes, keep = notes["changes"], notes["preserve"]
    target = {e for c in changes for e in c["elements"]}
    # "Keep smoke's silhouette" protects a property, not the entire smoke branch.
    protected = {e for c in keep if not c["goals"] for e in c["elements"]}
    goals = {g for c in changes for g in c["goals"]}
    report = {"feedback": notes, "output": root.path(), "trace": [], "controls": [],
              "limitations": [], "status": "review_only"}
    if not root.isDisplayFlagSet():
        report["limitations"].append("not_display_output")
    conflict = any(set(change["goals"]).intersection(constraint["goals"])
                   and (not constraint["elements"] or not change["elements"]
                        or set(change["elements"]).intersection(constraint["elements"]))
                   for change in changes for constraint in keep)
    if conflict or target & protected:
        report["limitations"].append("conflicting_constraints")
    if keep and not all(c["elements"] or c["goals"] for c in keep):
        report["limitations"].append("unresolved_constraint")
    if not goals:
        report["limitations"].append("clarify_visual_goal")
    queue = deque([(root, set(), ())])
    seen = set()
    budget = _MAX_PARMS
    controls = []
    while queue and len(seen) < _MAX_NODES:
        node, inherited, prior = queue.popleft()
        path = node.path()
        if path in seen:
            continue
        seen.add(path)
        op = node.type().nameComponents()[2]
        row = {"path": path, "type": node.type().name()}
        report["trace"].append(row)
        try:
            routes = _routes(node, op, row)
            scope = set(elements(node.name(), node=True)) | inherited
            if scope:
                row["element_hints"] = sorted(scope)
            warnings = list(prior)
            if len(node.outputs()) > 1:
                row["shared_output"] = True
                warnings.append("shared_output")
            if "cache" in row:
                warnings.append("check_cache")
            if len(routes) > 1 and op != "merge":
                warnings.append("verify_input_roles")
            if not scope and any(c["elements"] for c in keep):
                row["excluded"] = "unverified_element"
            elif scope & protected:
                row["excluded"] = "protected_element"
            elif scope and target and not scope & target:
                row["excluded"] = "other_element"
            if "stop" in row:
                continue
            if len(routes) > _MAX_NODES - len(queue):
                row["truncated_inputs"] = True
                report["limitations"].append("node_limit")
                routes = routes[:_MAX_NODES - len(queue)]
            if routes:
                row["inputs"] = {str(i): n.path() for i, n in routes}
            for _, upstream in routes:
                # A named composite does not identify the contents of each merge input.
                branch = set() if op == "merge" and len(routes) > 1 and not scope & protected else scope
                queue.append((upstream, branch, tuple(dict.fromkeys(warnings))))
            if (not goals or row.get("bypassed") or "excluded" in row or
                    op in ("switch", "merge", "filecache") or not budget):
                continue
            if not scope and target:
                warnings.append("unverified_element")
            if any(c["goals"] and (not c["elements"] or scope.intersection(c["elements"])) for c in keep):
                warnings.append("verify_preserved_properties")
            if len(scope) > 1:
                warnings.append("mixed_elements")
            relevant = {g for c in changes if not scope or not c["elements"] or scope.intersection(c["elements"])
                        for g in c["goals"]}
            if not relevant:
                continue
            for parm in node.parms():
                budget -= 1
                try:
                    control = _control(node, parm, relevant, warnings)
                    if control:
                        controls.append(control)
                except Exception:
                    row["incomplete_parameters"] = True
                if not budget:
                    report["limitations"].append("parameter_limit")
                    break
        except Exception:
            row["stop"] = "unreadable_node"
    if queue:
        report["limitations"].append("node_limit")
    if any("stop" in r for r in report["trace"]):
        report["limitations"].append("trace_boundary")
    if len(controls) > _MAX_CONTROLS:
        report["limitations"].append("control_limit")
    report["limitations"] = list(dict.fromkeys(report["limitations"]))
    if "conflicting_constraints" in report["limitations"]:
        controls.clear()
    controls.sort(key=lambda c: ("unverified_element" in c["checks"], len(c["checks"])))
    report["controls"] = controls[:_MAX_CONTROLS]
    return report


def inspect_controls(hou, args):
    feedback = args.get("feedback")
    kind = args.get("output_kind", "display")
    if not isinstance(feedback, str) or not feedback.strip() or len(feedback) > 2000:
        return {"success": False, "error": "请提供 1 到 2000 字的完整美术反馈"}
    if kind not in ("display", "render"):
        return {"success": False, "error": "output_kind 必须是 display 或 render"}
    notes = parse_feedback(feedback)
    try:
        if hou is None:
            raise ValueError("未检测到 Houdini API")
        root = _resolve(hou, args.get("node_path"), kind)
        report = _trace(root, notes)
        report["frame"] = hou.frame()
    except Exception as error:
        return {"success": False, "error": str(error), "data": {"feedback": notes}}
    return {"success": True, "data": report, "result": json.dumps(report, ensure_ascii=False, separators=(",", ":"))}
