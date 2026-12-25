"""A single ordered HOM edit with validated, resumable steps."""
import ast
import math
import re
import time

from .fx_versions import digest, reply, signature, records, changes

TYPES = ("null", "xform", "trail", "resample", "smooth", "fuse", "polywire", "attribblur",
         "attribpromote", "normal", "subdivide", "convert", "color", "sort", "facet", "reverse")
KEY = "houdini_agent_branch_step_v1"


def expression(text):
    if not isinstance(text, str) or len(text) > 120 or not re.fullmatch(r"[0-9.$FT +*/()-]+", text):
        raise ValueError("Expected arithmetic using $F or $T")
    if re.search(r"\$[FT][0-9.$FT]|[0-9.]\$|[FT](?![ */+)-]|$)", text):
        raise ValueError("Invalid frame variable")
    tree = ast.parse(text.replace("$F", "1").replace("$T", "1"), mode="eval")
    for n in ast.walk(tree):
        if not isinstance(n, (ast.Expression, ast.BinOp, ast.UnaryOp, ast.UAdd, ast.USub,
                              ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Constant)):
            raise ValueError("Unsupported expression")
    return text


def configure(hou, node, step):
    values, exprs = step.get("parms", {}), step.get("expressions", {})
    if set(values).intersection(exprs):
        raise ValueError("Parameter specified twice")
    for key, value in list(values.items()) + list(exprs.items()):
        if not re.fullmatch(r"[A-Za-z_]\w*", key):
            raise ValueError("Expected a local parameter name")
        parm = node.parm(key)
        if not parm or parm.parmTemplate().type().name() not in ("Int", "Float", "Toggle", "Menu"):
            raise ValueError("Unknown or non-numeric parameter " + key)
        if key in exprs:
            parm.setExpression(expression(value), language=hou.exprLanguage.Hscript)
            if parm.expression() != value:
                raise ValueError("Expression readback mismatch " + key)
        else:
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError("Expected a finite number")
            parm.set(value, follow_parm_reference=False)
            if not math.isclose(float(parm.eval()), value, rel_tol=1e-6, abs_tol=1e-8):
                raise ValueError("Parameter readback mismatch " + key)


def build(client, hou, args):
    start = time.perf_counter()
    created, reused, pending = [], [], None
    try:
        source = hou.node(args["node_path"])
        steps = args["steps"]
        if not source or source.type().category().name() != "Sop" or not 1 <= len(steps) <= 32:
            raise ValueError("Expected a SOP and 1-32 ordered steps")
        for item in records(hou).values():
            if changes(hou, item) or any(source.path().startswith(p+"/") for p in item["state"]):
                raise ValueError("Check approved branch status before building")
        parent = source.parent()
        if parent.isInsideLockedHDA():
            raise ValueError("Choose an editable network")
        for step in steps:
            name, kind = step["name"], step["type"]
            if not re.fullmatch("[A-Za-z_][A-Za-z0-9_]{0,62}", name) or kind not in TYPES:
                raise ValueError("Invalid step name or type")
            key = digest([source.path(), signature(source), step])
            node = parent.node(name)
            if node is not None:
                if node.userData(KEY) != digest([key, signature(node)]) or node.input(0) != source:
                    raise ValueError("Name conflict or edited step. Choose a fresh suffix for " + name)
                reused.append(node.path())
            else:
                pending = parent.createNode(kind, name, run_init_scripts=False)
                if pending.name() != name or pending.type().nameComponents()[2] != kind:
                    raise ValueError("Unexpected node resolution")
                pending.setInput(0, source)
                configure(hou, pending, step)
                pending.moveToGoodPosition()
                pending.setUserData(KEY, digest([key, signature(pending)]))
                node, pending = pending, None
                created.append(node.path())
            source = node
        result = reply(node_path=source.path(), created=created, reused=reused,
                       verified="Inputs and parameter readback only. Check cook and appearance separately.",
                       elapsed_ms=round((time.perf_counter()-start)*1000, 2))
    except Exception as exc:
        if pending is not None:
            try:
                pending.destroy()
            except Exception as cleanup:
                created.append(pending.path())
                exc = ValueError("%s. Inspect incomplete step: %s" % (exc, cleanup))
        result = dict(success=False, partial=bool(created or reused), resume_step=len(created)+len(reused),
                      error="%s. Keep verified prefix and retry the corrected recipe. Created %s, reused %s" %
                            (exc, created, reused))
    result.update(scene_changed=bool(created), verification={"created_paths": created, "reused_paths": reused})
    return result
