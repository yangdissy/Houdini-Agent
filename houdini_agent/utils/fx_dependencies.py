"""Bounded scene walks share these edges. Never cook to discover dependencies."""
import re


def _merge_sources(node):
    # references() may reflect a previous cook, especially in Manual mode.
    count = node.parm("numobj")
    if count is None or count.keyframes() or not count.rawValue().isdigit():
        raise ValueError("Cannot verify Object Merge inputs at " + node.path())
    size = int(count.rawValue())
    if size > 128:
        raise ValueError("Too many Object Merge targets at " + node.path())
    for i in range(1, size + 1):
        enabled = node.parm("enable%d" % i)
        if enabled is not None and not enabled.keyframes() and enabled.rawValue() in ("off", "0"):
            continue
        parm = node.parm("objpath%d" % i)
        path = parm.unexpandedString() if parm is not None and not parm.keyframes() else None
        # A wildcard, expression or time-dependent path cannot be proven for every frame.
        if not path or not re.fullmatch(r"[\w./-]+", path):
            raise ValueError("Use an explicit static Object Merge path at " + node.path())
        target = node.node(path)
        if target is None:
            raise ValueError("Unresolved Object Merge target at " + node.path())
        yield target
        if target.type().category().name() == "Object":
            outputs = [target.displayNode(), target.renderNode()]
            if not any(outputs):
                raise ValueError("Missing Object Merge output at " + target.path())
            yield from (n for n in outputs if n is not None)


def dependencies(node):
    """Direct wires plus HOM channel and path references, without recursive child scans."""
    edges = list(node.inputs())
    references = getattr(node, "references", None)
    if references is not None:
        edges.extend(references(False))
    if node.type().name().split("::")[0] == "object_merge":
        edges.extend(_merge_sources(node))
    unique = {n.path(): n for n in edges if n is not None and n.path() != node.path()}
    return tuple(unique.values())


def file_write_risk(node):
    """Return a reason for a potentially writing File SOP. Never evaluate its menu."""
    kind = node.type()
    if kind.name() != "file" or kind.category().name() != "Sop":
        return None
    mode = node.parm("filemode")
    token = mode.rawValue() if mode is not None and not mode.keyframes() else None
    if token not in ("read", "none"):
        return token if token in ("auto", "write") else "unknown"
    return None


def cache_read_block(node):
    """Guard implicit refreshes too, before geometry() or temporary Auto Update."""
    if node is None or not hasattr(node, "inputs"):
        return None
    try:
        pending, seen = [node], set()
        while pending:
            current = pending.pop()
            path = current.path()
            if path in seen:
                continue
            if len(seen) >= 128:
                return "Could not verify cache safety within 128 upstream nodes"
            seen.add(path)
            if file_write_risk(current):
                return "File SOP may write during a read. Use a read-only cache instead: " + path
            pending.extend(dependencies(current))
            if current.type().category().name() == "Object" and current == node:
                display = current.displayNode()
                if display is not None:
                    pending.append(display)
    except Exception as exc:
        return "Cannot verify upstream cache safety: " + str(exc)
    return None
