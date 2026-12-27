"""Batch-local identifiers shared by policy, replay detection and MCP. No HOM reads."""


def batch_node_id(spec, index):
    return spec.get("id") or spec.get("name") or f"node_{index+1}"


def register_batch_id(node_id, valid_ids, errors):
    if node_id in valid_ids:
        errors.append(f"[{node_id}] id 在 nodes 内重复")
    else:
        valid_ids[node_id] = None


def failed_item(entry):
    if entry.startswith("[") and "]" in entry:
        node_id, _, reason = entry[1:].partition("]")
        return dict(node_id=node_id, reason=reason.strip())
    return dict(node_id="", reason=entry)


def endpoints(conn):
    return conn.get("from") or conn.get("src"), conn.get("to") or conn.get("dst")


def batch_limit_error(nodes, links):
    if len(nodes) > 25:
        return "批量创建节点数超过上限 25"
    if len(links) > 50:
        return "批量连接数超过上限 50"


def validation_message(errors):
    return f"预校验失败（共 {len(errors)} 项），未创建任何节点:\n  - " + "\n  - ".join(errors)


def connection_reference_errors(connections, valid_ids):
    for index, conn in enumerate(connections):
        if not isinstance(conn, dict):
            yield f"connections[{index}] 不是 dict: {conn!r}"
            continue
        missing = [f"{key}='{ref}'" for key, ref in zip(("from", "to"), endpoints(conn))
                   if not ref or isinstance(ref, (dict, list)) or ref not in valid_ids]
        if missing:
            available = ", ".join(map(str, valid_ids)) or "(无)"
            yield f"connections[{index}] 端点不在 nodes 内: {', '.join(missing)}；可用 id: {available}"


def preflight_connections(name, args):
    """Reject duplicate IDs and dangling references before any scene guard or undo group."""
    if name != "create_nodes_batch":
        return None
    nodes, links = args.get("nodes"), args.get("connections") or []
    if not isinstance(nodes, (list, tuple)) or not isinstance(links, (list, tuple)):
        return None  # Leave other schema errors to the existing validator.
    limit = batch_limit_error(nodes, links)
    if limit:
        return dict(success=False, execution_stage="not_started", error=limit)
    ids, errors = {}, []
    for i, spec in enumerate(nodes):
        if isinstance(spec, dict):
            node_id = batch_node_id(spec, i)
            if not isinstance(node_id, (dict, list)):
                register_batch_id(node_id, ids, errors)
    errors.extend(connection_reference_errors(links, ids))
    if errors:
        return dict(success=False, execution_stage="not_started", result="", dry_run=bool(args.get("dry_run")),
                    error=validation_message(errors),
                    failed_count=len(errors), failed_items=[failed_item(e) for e in errors])
