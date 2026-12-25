"""Extra prompts for Direct Execute. This policy never grants tool or image access."""
import ast
import os
import re


# Keep ordinary HOM graph construction uninterrupted. Detect explicit side
# effects in the submitted code, including common local aliases. This is a
# review signal, not a sandbox or a substitute for the execution guardrails.
_REVIEW_CALLS = {
    "destroy", "deleteItems", "deleteNodes", "removeAllChildren", "clearAll",
    "render", "renderToMPlay", "renderToDisk", "submit", "submitJob", "submitJobs",
    "submitGraphAsJob", "executeGraph", "cookWorkItems", "cookAllOutputWorkItems",
    "pressButton", "executeButton", "hscript", "saveToFile", "saveToDisk", "save",
    "saveAsBackup", "saveAndIncrementFileName", "saveItemsToFile", "write_text",
    "write_bytes", "unlink", "remove", "rename", "replace", "move", "copyfile",
    "copy2", "rmtree", "rmdir", "truncate", "system", "Popen",
}
# Some method names are common in string or list processing as well.
_FILE_METHODS = {"remove", "replace", "rename", "move"}
_SHELL_READ = re.compile(
    r"(?:dir|ls|pwd|cd|echo|type|where|whoami|Get-ChildItem|Get-Location|Get-Content|Test-Path)"
    r"(?:[ \t]+[^&|;<>\r\n\x60$%()]*)?", re.I)


def _review_python(code):
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return True
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for item in node.names:
                aliases[item.asname or item.name] = item.name
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Attribute):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    aliases[target.id] = node.value.attr
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        func = call.func
        if isinstance(func, ast.Name):
            name = aliases.get(func.id, func.id)
        elif isinstance(func, ast.Attribute):
            name = func.attr
        else:
            continue
        if name == "open":
            pos = 0 if isinstance(func, ast.Attribute) and getattr(func.value, "id", "") != "io" else 1
            mode = next((kw.value for kw in call.keywords if kw.arg == "mode"),
                        call.args[pos] if len(call.args) > pos else None)
            if mode is not None and getattr(mode, "value", None) not in ("r", "rb", "rt"):
                return True
        if name in _FILE_METHODS and isinstance(func, ast.Attribute):
            if name == "replace" and len(call.args) >= 2 and getattr(func.value, "id", "") != "os":
                continue
            if name == "remove" and getattr(func.value, "id", "") not in ("os", "shutil"):
                continue
            if name == "move" and len(call.args) == 1:
                continue  # hou.NetworkMovableItem.move
        if name in _REVIEW_CALLS or name.lower().startswith(("submitjob", "submittofarm")):
            return True
        if name == "cook" and (call.args or any(k.arg == "force" and
                getattr(k.value, "value", None) is not False for k in call.keywords)):
            return True
        if name == "clear" and getattr(getattr(func, "value", None), "attr", "") == "hipFile":
            return True
    return False


def _new_destination(path):
    # The host resolves variables and relative names. A path we cannot
    # establish to be new must be reviewed before Houdini saves to it.
    if not path or not os.path.isabs(path) or any(c in path for c in "$\x60%"):
        return False
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        return False
    return False


def confirmation_reason(name, args, context):
    if name == "delete_node":
        path = args.get("node_path")
        created = context.get("agent_created_paths")
        if not isinstance(created, (set, frozenset)) or path not in created:
            return "删除已有节点需要确认 " + str(path)
    elif name == "save_hip" and not _new_destination(args.get("file_path")):
        return "保存当前 HIP 或覆盖已有文件需要确认"
    elif name == "execute_python" and _review_python(args.get("code", "")):
        return "脚本包含删除、写盘、渲染或任务执行操作，请核对影响范围"
    elif name == "execute_shell" and not _SHELL_READ.fullmatch(args.get("command", "").strip()):
        return "无法确认命令仅查询信息，请核对外部操作"
    elif name == "cook_node" and context.get("cook_preflight"):
        if not context["cook_preflight"](args["node_path"]):
            return "上游包含高风险节点或检查不完整，请核对计算范围"
    return None
