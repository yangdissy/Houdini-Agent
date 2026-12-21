"""Conservative checks for UI undo. Access Houdini objects only on the host thread."""

import hashlib


def plain_values(parms):
    """Unexpanded text distinguishes paths and expressions with equal evaluated values."""
    try:
        values = []
        for parm in parms:
            if parm.keyframes() or parm.getReferencedParm() != parm:
                return None
            raw = parm.rawValue()
            if not isinstance(raw, str):
                return None
            values.append(raw)
        return values or None
    except Exception:
        return None


def capture_parameter(node, parms, snapshot, old_raw):
    try:
        new_raw = plain_values(parms)
        if old_raw and new_raw and len(old_raw) == len(new_raw):
            snapshot.update(session_id=node.sessionId(), old_raw=old_raw, new_raw=new_raw)
    except Exception:
        pass  # Missing credentials disable this card, not the successful edit.


def restore_parameter(node, snapshot):
    """Do not follow references, flatten animation or overwrite subsequent edits."""
    if (type(snapshot.get('session_id')) is not int or node.sessionId() != snapshot['session_id']
            or not snapshot.get('old_raw') or not snapshot.get('new_raw')):
        return False
    name = snapshot['param_name']
    multi = snapshot.get('is_tuple', False)
    target = node.parmTuple(name) if multi else node.parm(name)
    if target is None:
        return False
    parts = list(target) if multi else [target]
    if plain_values(parts) != snapshot['new_raw'] or len(snapshot['old_raw']) != len(parts):
        return False
    current = list(target.eval()) if multi else target.eval()
    if current != snapshot['new_value']:
        return False
    old = snapshot['old_value'] if multi else [snapshot['old_value']]
    if not isinstance(old, (list, tuple)) or len(old) != len(parts):
        return False
    if not all(isinstance(value, (str, float, int)) for value in old):
        return False
    restore = [raw if isinstance(value, str) else value for value, raw in zip(old, snapshot['old_raw'])]
    if multi:
        target.set(restore)
    else:
        target.set(restore[0], follow_parm_reference=False)
    if plain_values(parts) != snapshot['old_raw']:
        raise RuntimeError('Parameter readback differs from the original snapshot')
    return True


def creation_state(node, batch_ids=()):
    """Compare authored parameters and wiring without cooking the node."""
    values = [(p.name(), p.rawValue(), tuple(k.asCode() for k in p.keyframes())) for p in node.parms()]
    wires = sorted((c.inputNode().sessionId(), c.outputIndex(),
                    c.outputNode().sessionId(), c.inputIndex())
                   for c in (*node.inputConnections(), *node.outputConnections())
                   if c.inputNode().sessionId() not in batch_ids or c.outputNode().sessionId() not in batch_ids)
    state = (node.type().name(), values, wires, node.comment(), tuple(node.position()))
    return hashlib.sha256(repr(state).encode('utf8')).hexdigest()


def record_created(node, targets):
    if targets is None:
        return
    try:
        targets.append(dict(path=node.path(), session_id=node.sessionId(), state=creation_state(node)))
    except Exception:
        pass


def input_source(node, index):
    """Houdini may bypass a deleted node. Keep the exact resulting source and port."""
    for conn in node.inputConnections():
        if conn.inputIndex() == index:
            return [conn.inputNode().sessionId(), conn.outputIndex()]
    return None


def deletion_guard(hou, parent, snapshot):
    sources = []
    endpoints = {}
    for conn in snapshot['input_connections']:
        path = conn['source_path']
        endpoints[path] = hou.node(path).sessionId()
    for conn in snapshot['output_connections']:
        path = conn['dest_path']
        dest = hou.node(path)
        sources.append(input_source(dest, conn['dest_input_index']))
        endpoints[path] = dest.sessionId()
    return {'parent_id': parent.sessionId(), 'endpoints': endpoints, 'sources': sources}
