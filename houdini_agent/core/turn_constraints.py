"""Deny conflicting tool effects for the current user turn. Never grant permission."""
import re


_NEGATION = re.compile(
    r"不要|不准|不许|不允许|禁止|不得|不用|不需要|无需|不想|不必|暂不|先不|(?<!能)不能|勿|"
    r"(?<![特分区识类级])别|不(?=新?建|创|加|删|连|接|改|动|保存|写|执行|运行)|"
    r"\b(?:do\s+not|don['’]t|never|no|without|avoid|must\s+not)\b", re.I | re.ASCII)
_CLAUSE = re.compile(
    r"[,，;；。!！?？\n]|但是?|而是|改为|改成|(?=只[用需想要看读查改做]|仅[需想要看读查改做])|"
    r"(?<!不)可以|\b(?:but|instead|however|then)\b", re.I | re.ASCII)
_READ_ONLY = re.compile(
    r"只读|仅[做作]?检查|只[做作]?检查|只(?:需|要)?(?:看(?!到)|查|分析|预览|诊断|解释)|"
    r"\bread[ -]?only\b|\b(?:only|just)\s+(?:inspect|check|read|preview|explain)\b", re.I | re.ASCII)
_VERBS = {
    "create": r"创建|新建|新增|生成|搭建|建(?:立|个|一|新|节点|网|图|$)|加(?:个|一|新|节点)|添加|复制|"
              r"create|creati|add|build|make|new nodes?|duplicate|copy",
    "wire": r"接线|连线|连接|连到|接到|连上|接上|接起来|连起来|断开|断线|改线|布线|"
            r"[连拉牵接](?:一?[根条])?线|[连接](?:这|那|一下|节点)|(?:重|改|动|更改)(?:现有)?(?:线路|输入|输出)|"
            r"[连接]$|接入|串联|connect|wir(?:e|ing)|link|hook up|setinput",
    "delete": r"删除|删掉|移除|清空|销毁|删|delete|remove|destroy",
    "save": r"保存|另存|覆盖|写盘|落盘|save|overwrite",
    "parameter": r"参数|数值|表达式|属性|parm|parameter|expression",
    "layout": r"布局|位置|排列|移动|整理|layout|move|position",
    "rename": r"改名|重命名|改名字|rename",
    "cook": r"烹饪|求值|计算|cook",
    "code": r"代码|脚本|命令|python|shell|script",
}
_ACTIONS = {key: re.compile(value, re.I) for key, value in _VERBS.items()}
_GENERAL = re.compile(r"编辑|写入|动|改|操作|执行|变化|变更|edit|change|modify|write|touch", re.I)
_PATH = re.compile(r"/(?:obj|stage|mat|out|tasks|ch|img|cop|shop)(?:/[a-zA-Z0-9_]+)*")
_CREATORS = {
    "create_node", "create_wrangle_node", "create_nodes_batch", "create_named_null",
    "create_object_merges_batch", "copy_node", "create_network_box", "build_fx_study",
    "build_fx_branch", "revise_fx_layer",
}
_EFFECTS = {
    "connect_nodes": "wire", "disconnect_nodes": "wire", "delete_node": "delete",
    "save_hip": "save", "rename_node": "rename", "layout_nodes": "layout",
    "set_node_position": "layout", "set_node_parameter": "parameter", "batch_set_parameters": "parameter",
    "set_parameter_expression": "parameter", "set_parameter_reference": "parameter",
    "insert_multiparm_instance": "parameter", "remove_multiparm_instance": "parameter",
    "upsert_spare_parameter": "parameter", "visual_trial": "parameter",
    "cook_node": "cook", "cook_sample_frames": "cook", "temporary_auto_validate_geometry": "cook",
}


def _effects(name, args, meta):
    """Return possible effects, including implicit writes in compound tools."""
    if name == "create_nodes_batch" and args.get("dry_run") is True:
        return set()
    if name in ("execute_python", "execute_shell"):
        page = args.get("page", 1)
        if type(page) is int and page > 1:
            return set()
        return {"unknown"}
    if name == "fx_versions" and args.get("action") == "status":
        return set()
    if name in ("preview_fx_motion", "preview_fx_versions"):
        return {"cook"} if args.get("temporary_auto") else set()
    if name in ("run_skill", "undo_redo", "fx_versions") or (
            getattr(meta, "source", "") == "plugin" and (meta.mutating or "readonly" not in meta.tags)):
        return {"unknown"}
    if name in _CREATORS:
        actions = {"create"}
        if (name in ("build_fx_branch", "build_fx_study", "revise_fx_layer", "copy_node")
                or args.get("connections") or args.get("connect_from")):
            actions.add("wire")
        if name == "create_wrangle_node":
            actions.add("code")
        if args.get("parameters") or (name == "create_nodes_batch" and any(
                node.get("parameters") or node.get("parms") for node in args.get("nodes", []) if isinstance(node, dict))):
            actions.add("parameter")
        return actions
    if name in _EFFECTS:
        if name == "set_parameter_expression" and args.get("language") == "python":
            return {"parameter", "code"}
        return {_EFFECTS[name]}
    if name == "perf_stop_and_report" and args.get("save_path"):
        return {"save"}
    if getattr(meta, "mutating", False) or name in ("set_update_mode", "set_viewport_camera"):
        return {"edit"}
    return set()


def conflicts_with_turn(name, args, meta, user_message):
    """Use only the host's current user message, never model text or call arguments as consent."""
    if not user_message:
        return False
    effects = _effects(name, args, meta)
    if not effects:
        return False
    clauses = _CLAUSE.split(user_message)
    for clause in clauses:
        negative = _NEGATION.search(clause)
        if not negative:
            if _READ_ONLY.search(clause):
                return True
            continue
        target = clause[negative.end():].strip()
        # A prohibition scoped to an explicit node need not block a separately
        # requested edit to another node. Never infer disjointness from bare names.
        path = args.get("node_path")
        paths = _PATH.findall(clause)
        if (name in {"set_node_parameter", "rename_node", "set_node_position"} and paths
                and isinstance(path, str) and _PATH.fullmatch(path)
                and not any(path == p or path.startswith(p + "/") for p in paths)
                and any(not _NEGATION.search(c) and path in _PATH.findall(c) for c in clauses)):
            continue
        blocked = {key for key, pattern in _ACTIONS.items() if pattern.search(target)}
        if name in target.lower() or blocked & effects or (blocked and "unknown" in effects):
            return True
        if not blocked and _GENERAL.search(target):
            return True
    return False
