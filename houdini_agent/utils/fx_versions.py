"""Scene-local approved branches. Persist on the artist's next HIP save."""
import hashlib
import json
import uuid
from pathlib import Path

from .fx_dependencies import dependencies

KEY = "houdini_agent_approved_v1"
IDENTITY = "houdini_agent_approval_id"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def signature(node):
    # Do not evaluate expressions or include downstream consumers, selection or display.
    parms = [(p.name(), p.rawValue(), [k.asCode() for k in p.keyframes()]) for p in node.parms()]
    inputs = [(c.inputIndex(), c.inputNode().path(), c.outputIndex()) for c in node.inputConnections()]
    return digest([node.type().name(), parms, inputs, node.isBypassed()])


def records(hou):
    root = hou.node("/obj")
    value = root.userData(KEY) if root and hasattr(root, "userData") else None
    return json.loads(value) if isinstance(value, str) and value else {}


def snapshot(node):
    pending, state = [node], {}
    while pending:
        current = pending.pop()
        path = current.path()
        if path in state:
            continue
        if len(state) >= 128:
            raise ValueError("Upstream limit exceeded. Approve an isolated cache instead")
        state[path] = signature(current)
        pending.extend(dependencies(current))
    return state


def cache_stamp(node, frame):
    file_path = Path(node.parm("file").evalAtFrame(frame))
    try:
        stat = file_path.stat() if file_path.is_absolute() else None
    except OSError:
        stat = None
    return digest([str(file_path), (stat.st_size, stat.st_mtime_ns) if stat else None])


def changes(hou, record):
    node = hou.node(record["path"])
    if not node or node.userData(IDENTITY) != record["id"]:
        return [record["path"]]
    # Old approvals may not include external references. Never silently trust
    # a newly discovered edge or a dependency that can no longer be resolved.
    try:
        live = snapshot(node)
    except Exception:
        return [record["path"]]
    changed = sorted(set(live) - set(record["state"]))
    for path, sig in record["state"].items():
        current = hou.node(path)
        if live.get(path) != sig:
            changed.append(path)
        elif path in record.get("cache", {}) and cache_stamp(current, record["frame"]) != record["cache"][path]:
            changed.append(path)
    return changed


def summary(hou):
    return [{"path": r["path"], "protected_count": len(r["state"]), "changed": changes(hou, r)}
            for r in records(hou).values()]


def guard(hou, name, args):
    from .tool_registry import _MUTATING_TOOLS
    if name not in _MUTATING_TOOLS or name in {
            "fx_versions", "preview_fx_versions", "preview_fx_motion", "build_fx_branch",
            "save_hip", "cook_sample_frames", "set_display_flag", "set_node_position", "layout_nodes"}:
        return
    if name == "run_skill":
        # The UI dispatches built-in documentation skills on a worker. Even
        # looking up /obj for a lock would be an off-thread HOM operation.
        from ..skills import is_hou_free_skill
        if is_hou_free_skill(args.get("skill_name", "")):
            return
        import threading
        if threading.current_thread() is not threading.main_thread():
            return "Scene skills require the Houdini main thread"
    if not hasattr(hou, "node"):
        return
    items = records(hou)
    if not items:
        return
    protected = set()
    for item in items.values():
        if changes(hou, item):
            return "Approved branch changed. Inspect fx_versions status and resolve before editing"
        protected.update(item["state"])
    # Only allow edits with known, canonical destinations. Opaque code can also overwrite caches.
    if name == "connect_nodes":
        paths = [args.get("to_path")]
    elif name == "set_parameter_reference":
        paths = [args.get("target_node_path")]
    elif name == "batch_set_parameters":
        paths = args.get("node_paths")
    elif name in ("disconnect_nodes", "set_node_parameter", "set_parameter_expression",
                  "rename_node", "delete_node", "set_node_flags", "upsert_spare_parameter",
                  "insert_multiparm_instance", "remove_multiparm_instance", "visual_trial"):
        paths = [args.get("node_path")]
    else:
        paths = []
    if paths and isinstance(paths, list):
        for path in paths:
            node = hou.node(path) if isinstance(path, str) and path.startswith("/") else None
            if not node or any(node.path() == p or p.startswith(node.path()+"/")
                               or node.path().startswith(p+"/") for p in protected):
                break
            parm = args.get("param_name") or args.get("parm_name") or args.get("target_param_name")
            if parm and ("/" in parm or (node.parm(parm) and node.parm(parm).getReferencedParm().node() != node)):
                break
        else:
            return
    return ("Approved FX protected. Use fx_versions fork or build_fx_branch downstream. "
            "Release only on explicit artist instruction. Protected outputs: " + ", ".join(items))


def manage(client, hou, args):
    action, path = args.get("action"), args.get("node_path")
    items = records(hou)
    root = hou.node("/obj")
    if action == "status":
        return reply(approved=summary(hou))
    node = hou.node(path) if path else None
    if action == "release" and path in items:
        if node and node.userData(IDENTITY) == items[path]["id"]:
            node.destroyUserData(IDENTITY)
        del items[path]
    elif not node or node.type().category().name() != "Sop" or node.path() != path:
        return dict(success=False, error="Supply an absolute SOP path")
    elif action == "approve" and path not in items:
        state = snapshot(node)
        frame = float(hou.frame())
        cache = {p: cache_stamp(hou.node(p), frame) for p in state
                 if hou.node(p).type().name() == "file" and hou.node(p).parm("file") is not None}
        token = uuid.uuid4().hex
        node.setUserData(IDENTITY, token)
        items[path] = dict(path=path, state=state, id=token, frame=frame, cache=cache)
    elif action in ("fork", "restore") and path in items:
        changed = changes(hou, items[path])
        if changed:
            return dict(success=False, error="Original changed. Cannot restore or fork", changed=changed)
        if action == "restore":
            node.setDisplayFlag(True)
            return reply(display_path=path, preserved_candidates=True)
        branch = node.parent().createNode("null", "FX_REVISION")
        try:
            branch.setInput(0, node)
            branch.moveToGoodPosition()
        except Exception:
            branch.destroy()
            raise
        return reply(node_path=branch.path(), original=path)
    else:
        return dict(success=False, error="Inspect fx_versions status before changing approval")
    if items:
        root.setUserData(KEY, json.dumps(items))
    else:
        root.destroyUserData(KEY)
    return reply(action=action, approved=list(items))


def reply(**data):
    return dict(success=True, result=json.dumps(data), data=data)
