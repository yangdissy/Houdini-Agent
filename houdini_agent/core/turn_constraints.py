"""Deny conflicting tool effects for the current user turn. Never grant permission."""
import re
from typing import NamedTuple


# Do not confuse a request to stop a profiler or clear a selection with
# withdrawal of the current task. Match task references and standalone stops.
_TASK_REF = r"(?:刚才|刚刚|前面|之前|上面|原来|[上本这那]一?[轮次条件步项]|(?:当前|[上这那]个)(?=的?(?:事|任务|计划|请求|指令|操作|方案|了|$)))"
_WITHDRAW = re.compile(
    r"(?<![计估])算了|不(?:用|需要|要)了|打住|到此为止|就到这[里儿]?|先放一?放|"
    r"^(?:请|麻烦)?先?(?:等一下|等等|稍等|等一等)[啊吧哈]?$|"
    r"(?:别|不要|不用|不再|不必|无需|不想|不需要|不)(?:再)?(?:往下)?(?:继续|做|干|执行|操作|往下|弄|搞|进行)"
    rf"(?:下去|做|执行|操作)?(?:{_TASK_REF}的?(?:事|任务|计划|请求|指令|操作|方案)?)?[了吧啊啦哈]*$|"
    r"(?:取消|撤回|暂停|停止|中止|终止|停下?|停一停)"
    r"(?:一下|下来|住|掉|了|吧|啊|啦|哈|执行|操作|继续|处理|任务|计划|请求|指令|工作|运行|这件事|\s)*$|"
    rf"(?:取消|撤回|暂停|停止|中止|终止)\s*{_TASK_REF}|"
    r"(?<!/)\b(?:never\s*mind|forget it|call it off|(?:do not|don['’]t)\s+(?:continue|proceed|go ahead)|"
    r"(?:stop|cancel|pause|abort|withdraw)(?:\s+(?:it|that|this|the|my|current|previous|last|task|request|plan|operation|now|please))*)\s*$",
    re.I | re.ASCII)


def withdraws_task(text):
    for clause in re.split(r"[,，;；。.!！?？\n]", text):
        clause = clause.strip()
        match = _WITHDRAW.search(clause)
        if match and not re.search(r"(?:别|不要|不要再|不用|不能|不想|勿|不|do not|don['’]t)\s*$",
                                   clause[:match.start()], re.I):
            return True
    return False


_NEGATION = re.compile(
    r"(?<!要)不要|不是|不准|不许|不允许|不可以|禁止|不得|不用|不需要|无需|不想|不必|暂不|先不|(?<!能)不能|勿|"
    r"(?<![特分区识类级])别|不(?=新?建|创|加|搭|添|做|删|连|接|修?改|调整|动|碰|保存|写|执行|运行)|"
    r"\b(?:do\s+not|don['’]t|never|no|without|avoid|must\s+not)\b", re.I | re.ASCII)
_CLAUSE = re.compile(
    r"[,，;；。!！?？\n]|但是?|不过|而是|然后|改为|改成|(?=只[用需想要看读查改做]|仅[需想要看读查改做])|"
    r"(?<!不)可以|\b(?:but|instead|however|then)\b", re.I | re.ASCII)
_PATH_CLAUSE = re.compile(
    r"[,，;；。!！?？\n]|但是?|不过|而是|然后|(?=(?:只|仅)(?:改|修改|调整|设置|允许|删除)\s*/)|"
    r"\b(?:but|instead|however|then)\b", re.I | re.ASCII)
_READ_ONLY = re.compile(
    r"(?:仅|只)(?:需|要)?(?:做|作)?(?:读|看(?!到)|查|检查|分析|预览|诊断|解释)|"
    r"\bread[ -]?only\b|\b(?:only|just)\s+(?:inspect|check|read|preview|explain)\b", re.I | re.ASCII)
_VERBS = {
    "create": r"创建|新建|新增|生成|搭(?:建|网|图)|建(?:立|个|一|新|节点|网|图|$)|加(?:个|一|新|节点)|添加|复制|"
              r"create|creati|add|build|make|new nodes?|duplicate|copy",
    "wire": r"接线|连线|连接|连到|接到|连上|接上|接起来|连起来|断开|断线|改线|布线|"
            r"[连拉牵接](?:一?[根条])?线|[连接](?:这|那|一下|节点)|(?:重|改|动|更改)(?:现有)?(?:线路|输入|输出)|"
            r"[连接](?:$|在一起)|接入|串联|connect|wir(?:e|ing)|link|hook up|setinput",
    "delete": r"删除|删掉|移除|清空|销毁|删|delete|remove|destroy",
    "save": r"保存|另存|覆盖|写盘|落盘|save|overwrite",
    "parameter": r"参数|数值|表达式|属性|parm|parameter|expression",
    "layout": r"布局|位置|排列|移动|整理|layout|move|position",
    "rename": r"改名|重命名|改名字|rename",
    "cook": r"烹饪|求值|计算|cook",
    "camera": r"相机|镜头|camera|viewport",
    "undo": r"撤销|重做|undo|redo",
    "code": r"代码|脚本|命令|python|shell|script",
}
_ACTIONS = {key: re.compile(value, re.I) for key, value in _VERBS.items()}
_GENERAL = re.compile(r"编辑|写入|动|碰|改|调整|操作|执行|变化|变更|edit|change|modify|write|touch", re.I)
_PATH = re.compile(r"(?<![\w./])/(?:obj|stage|mat|out|tasks|ch|img|cop|shop)(?:/\w+)*(?![\w/.*?%-])", re.ASCII)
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
    # fx_preview switches from Manual to Auto even without a temporary_auto flag.
    "preview_fx_versions": "cook", "set_viewport_camera": "camera",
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
    if name == "preview_fx_motion":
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
    if name == "perf_start_profile" and args.get("force_cook_node"):
        return {"cook"}
    if name in {"remember_memory", "add_todo", "update_todo", "create_plan", "update_plan_step",
                "perf_start_profile", "perf_stop_and_report", "run_isolated_probe"}:
        return {"edit"}
    if getattr(meta, "mutating", False) or name == "set_update_mode":
        return {"edit"}
    return set()


class _PathLimit(NamedTuple):
    blocked: frozenset
    # Each exception is one action on one exact, disjoint, user-named target.
    exceptions: frozenset


def _path_limit(blocked, protected, clauses):
    exceptions = set()
    for clause in clauses:
        paths = _PATH.findall(clause)
        action = _PATH.sub(" ", clause)
        if (not paths or _NEGATION.search(action) or _READ_ONLY.search(action)
                or re.search(r"或|还是|任选|二选|其中|哪个|一个|也许|可能|是否|能否|如果|\b(?:or|maybe|if)\b", action, re.I)):
            continue
        effects = {key for key, pattern in _ACTIONS.items() if pattern.search(action)}
        if re.search(r"查|看|检查|只读|inspect|read|check|show", action, re.I):
            continue
        if not effects and _GENERAL.search(action):
            effects = {"parameter"}
        if len(effects) != 1:
            # Multiple actions and targets need separate clauses to pair them.
            continue
        if not re.search(r"改|设|调|动|写|删除?|创建|新建|接|连|移动|整理|布局|允许|可以|"
                         r"change|modify|edit|set|delete|remove|create|connect|wire|rename|move|layout", action, re.I):
            continue
        for path in paths:
            if not any(path == p or path.startswith(p + "/") or p.startswith(path + "/") for p in protected):
                exceptions.update((effect, path) for effect in effects)
    return _PathLimit(frozenset(blocked), frozenset(exceptions))


# Only exempt tools whose complete target set can be checked before dispatch.
_TARGETS = {
    "set_node_parameter": "node_path", "set_node_position": "node_path", "rename_node": "node_path",
    "delete_node": "node_path", "disconnect_nodes": "node_path",
    "batch_set_parameters": "node_paths", "layout_nodes": "node_paths",
    "create_node": "parent_path", "create_nodes_batch": "parent_path",
    "connect_nodes": "from_path to_path",
}


def _matches_exception(limit, name, args, effects):
    if name not in _TARGETS or len(effects) != 1:
        return False
    effect = next(iter(effects))
    paths = {path for action, path in limit.exceptions if action == effect}
    if args is None:  # schema discovery only; execution must supply every target
        return bool(paths)
    keys = _TARGETS[name]
    targets = args.get(keys) if keys == "node_paths" else [args.get(k) for k in keys.split()]
    return (isinstance(targets, list) and bool(targets)
            and all(isinstance(t, str) and t in paths for t in targets))


def restrictions(user_message):
    """Compile only denials. Keep no user text in run state or audit records."""
    if withdraws_task(user_message):
        return frozenset({"*"})
    denied = set()
    clauses = (_PATH_CLAUSE if _PATH.search(user_message) else _CLAUSE).split(user_message)
    for clause in clauses:
        negative = _NEGATION.search(clause)
        if not negative:
            if _READ_ONLY.search(clause):
                # "Only inspect the camera, then create a node" limits the
                # inspection clause. A global read-only instruction still wins.
                if re.search(r"只读|\bread[ -]?only\b", clause, re.I | re.ASCII):
                    denied.add("*")
                    continue
                other = " ".join(c for c in clauses if not _NEGATION.search(c)
                                 and not re.search(r"查|看|分析|诊断|inspect|read|check", c, re.I))
                explicit = {key for key, pattern in _ACTIONS.items() if pattern.search(other)}
                denied.update((set(_ACTIONS) | {"unknown", "edit"}) - explicit)
            continue
        paths = _PATH.findall(clause)
        target = _PATH.sub(" ", clause[negative.end():]).strip()
        blocked = {key for key, pattern in _ACTIONS.items() if pattern.search(target)}
        denied.update(re.findall(r"[a-z]\w*_\w+", target.lower(), re.ASCII))
        if not blocked and (_GENERAL.search(target) or paths):
            blocked.add("*")
        if paths and blocked:
            denied.add(_path_limit(blocked, paths, clauses))
        else:
            denied.update(blocked)
    return frozenset(denied)


def conflicts(name, args, meta, denied):
    if not denied:
        return False
    effects = _effects(name, args or {}, meta)
    if not effects:
        return False
    if "*" in denied or "unknown" in effects or name in denied or effects & denied:
        return True
    return any(isinstance(limit, _PathLimit) and ("*" in limit.blocked or effects & limit.blocked)
               and not _matches_exception(limit, name, args, effects) for limit in denied)


def conflicts_with_turn(name, args, meta, context):
    denied = restrictions(context.get("user_message") or "") | context.get("inherited_limits", frozenset())
    return conflicts(name, args, meta, denied)


def scoped_candidate(name, meta, denied):
    """A negative clause may mention the same action as a separate, allowed target."""
    effects = _effects(name, {}, meta)
    return any(isinstance(rule, _PathLimit) and _matches_exception(rule, name, None, effects)
               for rule in denied)
