# -*- coding: utf-8 -*-
"""
ToolRegistry — 统一工具注册中心

将三套能力系统（Core Tools / Skills / Plugin Tools）统一管理：
  - 按模式获取可用工具列表 (agent / ask / plan_planning / plan_executing)
  - 统一执行入口
  - 支持工具启用/禁用（持久化到 config/plugins.json）
  - 为 UI 提供工具列表元数据
"""

import json
import hashlib
import re
import threading
import traceback
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set
from dataclasses import dataclass, field, replace

from ..core.harness_policy_config import get_security_policy


# ─────────────────────────────────────────────
# 数据模型
# ─────────────────────────────────────────────

@dataclass
class ToolMeta:
    """工具元数据"""
    name: str                                    # 唯一标识
    schema: dict                                 # OpenAI function calling schema
    handler: Optional[Callable] = None           # 执行函数 (args: dict) -> dict；可为 None（由 MCP Client 分派）
    source: str = "core"                         # "core" | "skill" | "plugin" | "user"
    plugin_name: str = ""                        # 如果是插件工具，插件名
    tags: Set[str] = field(default_factory=set)  # {"readonly", "geometry", "network", "system", ...}
    modes: Set[str] = field(default_factory=set) # {"agent", "ask", "plan_planning", "plan_executing"}
    enabled: bool = True                         # 是否启用
    concurrency_safe: bool = False               # 是否允许与其他工具并发执行
    risk_level: str = "normal"                  # "low" | "normal" | "high"
    runtime: str = "houdini"                    # "houdini" | "local"
    requires_confirmation: bool = True           # Confirm Mode 下是否需要用户确认
    path_kinds: Dict[str, str] = field(default_factory=dict)  # 参数名 -> "node" | "file"
    mutating: bool = False                       # 是否修改 Houdini/网络状态
    undo: bool = False                           # 是否需要 Houdini undo group
    cook_triggering: bool = False                # 是否在执行前启用 cook guard
    cook_before_read: bool = False               # 是否在读取前定向 cook
    cache_invalidation: bool = False             # 是否使本轮网络读取缓存失效
    execution_barrier: bool = False              # 是否分隔执行段并在成功后失效读取缓存
    external_mcp_visible: bool = False           # 是否允许被外部 MCP 配置进一步选择

    def execution_semantics(self) -> Dict[str, bool]:
        """Return the Houdini runtime facts owned by this registration."""
        return {
            "mutating": bool(self.mutating),
            "undo": bool(self.undo),
            "cook_triggering": bool(self.cook_triggering),
            "cook_before_read": bool(self.cook_before_read),
            "execution_barrier": bool(self.execution_barrier),
        }

    def required_args(self) -> tuple:
        parameters = self.schema.get("function", {}).get("parameters", {})
        required = parameters.get("required", []) if isinstance(parameters, dict) else []
        return tuple(str(key) for key in required if isinstance(key, str) and key)


class ToolRegistrationError(ValueError):
    """Raised when registration would ambiguously replace another owner."""


# ─────────────────────────────────────────────
# 模式推断辅助（仅用于核心工具自动注册）
# ─────────────────────────────────────────────

# 只读标签推断
_READONLY_TOOLS = frozenset({
    'inspect_fx_controls',
    'get_network_structure', 'get_node_parameters', 'get_parameter_schema', 'find_parameter_references', 'list_multiparm_instances', 'inspect_node', 'get_node_connections',
    'suggest_connection', 'preview_node_operation', 'validate_node_network', 'list_children', 'find_nodes',
    'get_geometry_summary', 'get_geometry_points', 'get_geometry_primitives',
    'get_usd_prim_info', 'get_usd_layer_stack', 'get_top_network_status',
    'analyze_top_dependencies', 'list_top_work_items', 'get_top_errors', 'build_pdg_expression',
    'get_scene_snapshot',
    'read_selection', 'search_node_types', 'semantic_search_nodes',
    'check_errors',
    'verify_network', 'web_search', 'fetch_webpage',
    'search_local_doc', 'get_houdini_node_doc', 'list_skills',
    'capture_viewport', 'visual_review', 'capture_network', 'search_memory', 'preview_layout_nodes',
    'get_operation_status', 'list_operation_receipts',
    'inspect_tool_contract', 'search_tool_contracts', 'read_tool_result',
    'inspect_python', 'inspect_frame_range_risk',
})

_LOCAL_RUNTIME_TOOLS = frozenset({
    "run_isolated_probe",
    "execute_shell", "search_local_doc", "list_skills", "web_search", "fetch_webpage",
    "get_operation_status", "list_operation_receipts",
    "inspect_tool_contract", "search_tool_contracts", "read_tool_result",
})

_CONCURRENCY_SAFE_TOOLS = frozenset({
    'web_search',
    'fetch_webpage',
    'search_local_doc',
    'list_skills',
    'search_memory',
    'get_operation_status',
    'list_operation_receipts',
})

_ASYNC_PREFERRED_TOOLS = frozenset({
    'web_search',
    'fetch_webpage',
    'execute_shell',
})


def resolve_tool_runtime(registry, tool_name: str) -> str:
    """Return the registered runtime, defaulting unknown tools to Houdini."""
    meta = registry.get_meta(tool_name)
    return meta.runtime if meta is not None else "houdini"

_EXTERNAL_MCP_VISIBLE_TOOLS = frozenset({
    "create_node",
    "set_node_parameter",
    "connect_nodes",
    "rename_node",
    "layout_nodes",
    "set_node_flags",
    "get_network_structure",
    "get_geometry_points",
    "get_geometry_primitives",
    "get_usd_prim_info",
    "get_usd_layer_stack",
    "get_top_network_status",
    "analyze_top_dependencies",
    "list_top_work_items",
    "get_top_errors",
    "read_selection",
})

_MUTATING_TOOLS = frozenset({
    'build_fx_branch',
    'fx_versions',
    'preview_fx_motion',
    'revise_fx_layer',
    'preview_fx_versions',
    'build_fx_study',
    'create_node', 'create_nodes_batch', 'create_named_null', 'delete_node',
    'rename_node', 'set_node_parameter', 'set_parameter_expression', 'set_parameter_reference',
    'upsert_spare_parameter',
    'insert_multiparm_instance',
    'remove_multiparm_instance',
    'create_object_merges_batch',
    'batch_set_parameters', 'connect_nodes', 'disconnect_nodes', 'copy_node',
    'create_wrangle_node', 'set_display_flag', 'set_node_flags', 'layout_nodes', 'set_node_position',
    'create_network_box', 'add_nodes_to_box', 'set_network_box_comment',
    'execute_python', 'save_hip', 'cook_sample_frames', 'visual_trial',
    'run_skill', 'undo_redo',
})


def is_fx_observation(name, args):
    """No persistent edit intended. Keep authorization and execution barriers intact."""
    return (name in {"preview_fx_motion", "preview_fx_versions"}
            or (name == "fx_versions" and args.get("action") == "status"))


_EXECUTION_BARRIER_TOOLS = frozenset(
    set(_MUTATING_TOOLS) | {
        "cook_node",
        "set_update_mode", "set_viewport_camera", "temporary_auto_validate_geometry",
        "perf_start_profile", "perf_stop_and_report",
    }
)

_NODE_PATH_KEYS = frozenset({
    "node_path", "source_path", "source_paths", "target_path", "network_path", "parent_path",
    "from_path", "to_path", "input_path", "path", "root_path", "camera_path",
})

_FILE_PATH_KEYS = frozenset({"file_path", "output_path"})


def _infer_path_kinds(schema: dict) -> Dict[str, str]:
    parameters = schema.get("function", {}).get("parameters", {})
    properties = parameters.get("properties", {}) if isinstance(parameters, dict) else {}
    if not isinstance(properties, dict):
        return {}
    return {
        key: "node" if key in _NODE_PATH_KEYS else "file"
        for key in properties
        if key in _NODE_PATH_KEYS or key in _FILE_PATH_KEYS
    }

_COOK_TRIGGERING_TOOLS = frozenset({
    'build_fx_study', 'revise_fx_layer',
    'connect_nodes', 'set_display_flag', 'set_node_parameter',
    'batch_set_parameters', 'execute_python', 'run_skill', 'cook_sample_frames',
})

_COOK_BEFORE_READ_TOOLS = frozenset({
    'get_network_structure', 'get_node_parameters', 'list_children',
    'check_errors', 'verify_network', 'capture_viewport',
})

_DEFAULT_HISTORY_QUERY_TOOLS = frozenset({
    'inspect_fx_controls',
    'get_network_structure', 'get_node_parameters', 'get_parameter_schema', 'inspect_node',
    'get_node_connections', 'suggest_connection', 'preview_node_operation', 'validate_node_network',
    'list_children', 'find_nodes', 'get_geometry_summary', 'get_scene_snapshot',
    'read_selection', 'search_node_types',
    'semantic_search_nodes', 'check_errors', 'verify_network',
    'search_local_doc', 'get_houdini_node_doc',
    'execute_python', 'execute_shell', 'web_search', 'fetch_webpage',
    'run_skill', 'list_skills',
    'capture_viewport', 'visual_review', 'capture_network',
})

_DEFAULT_COMPRESSION_OPERATION_TOOLS = frozenset({
    'create_node', 'create_nodes_batch', 'create_named_null', 'connect_nodes', 'cook_node', 'cook_sample_frames',
    'set_node_parameter', 'create_wrangle_node',
})

_DEFAULT_THINKING_SIMPLE_SUCCESS_TOOLS = frozenset({
    'create_node', 'get_node_parameters', 'get_parameter_schema', 'inspect_node', 'get_node_connections',
    'suggest_connection', 'preview_node_operation', 'validate_node_network',
    'list_children', 'find_nodes', 'get_geometry_summary', 'get_scene_snapshot',
    'read_selection', 'check_errors', 'verify_network', 'visual_review',
})

_DEFAULT_THINKING_DEEP_TOOLS = frozenset({
    'connect_nodes', 'cook_node', 'cook_sample_frames', 'create_named_null', 'delete_node', 'disconnect_nodes', 'rename_node', 'preview_layout_nodes',
    'set_node_parameter', 'batch_set_parameters', 'create_nodes_batch',
    'create_wrangle_node', 'copy_node', 'set_display_flag', 'set_node_flags',
    'execute_python', 'execute_shell', 'save_hip', 'run_skill',
})

_DEFAULT_LOOP_GUIDANCE_QUERY_TOOLS = frozenset({
    'get_parameter_schema', 'search_node_types', 'search_local_doc',
    'list_node_parameters', 'get_node_info', 'search_parameters',
})


def build_default_tool_execution_profile() -> Dict[str, Set[str]]:
    """Return fallback runtime classifications used before registry metadata is ready."""
    return {
        "async_tools": set(_ASYNC_PREFERRED_TOOLS),
        "batch_readonly_tools": set(_READONLY_TOOLS - _ASYNC_PREFERRED_TOOLS),
        "history_query_tools": set(_DEFAULT_HISTORY_QUERY_TOOLS),
        "compression_query_tools": set(_DEFAULT_HISTORY_QUERY_TOOLS),
        "compression_operation_tools": set(_DEFAULT_COMPRESSION_OPERATION_TOOLS),
        "thinking_simple_success_tools": set(_DEFAULT_THINKING_SIMPLE_SUCCESS_TOOLS),
        "thinking_deep_tools": set(_DEFAULT_THINKING_DEEP_TOOLS),
        "loop_guidance_query_tools": set(_DEFAULT_LOOP_GUIDANCE_QUERY_TOOLS),
        "execution_barrier_tools": set(_EXECUTION_BARRIER_TOOLS),
    }


def _infer_modes(name: str, policy=None) -> Set[str]:
    """根据工具名自动推断适用模式"""
    modes = {"agent", "plan_executing"}  # 所有工具默认可在 Agent 和 Plan 执行阶段使用
    snapshot = policy if policy is not None else get_security_policy()
    if snapshot.error:
        return set()
    for mode, names in snapshot.tools["mode_tools"].items():
        if name in names:
            modes.add(mode)
    return modes


def _infer_tags(name: str) -> Set[str]:
    """根据工具名自动推断标签"""
    tags: Set[str] = set()
    if name in _READONLY_TOOLS:
        tags.add("readonly")
    # 几何/网络相关
    geo_kw = ('node', 'network', 'connect', 'create', 'delete', 'display',
              'parameter', 'children', 'selection', 'wrangle', 'copy', 'batch',
              'geometry', 'scene',
              'inputs', 'flag', 'layout', 'box')
    lower_name = name.lower()
    for kw in geo_kw:
        if kw in lower_name:
            tags.add("network")
            break
    # 系统/Shell
    if name in ('execute_python', 'execute_shell', 'save_hip', 'undo_redo'):
        tags.add("system")
    # 搜索/文档
    if name in ('web_search', 'fetch_webpage', 'search_local_doc', 'get_houdini_node_doc'):
        tags.add("docs")
    # 异步优先（不依赖 Houdini 主线程）
    if name in _ASYNC_PREFERRED_TOOLS:
        tags.add("async")
    # Skill
    if name.startswith("skill_") or name in ('run_skill', 'list_skills'):
        tags.add("skill")
    # 任务管理
    if name in ('add_todo', 'update_todo'):
        tags.add("task")
    if name in {"get_usd_prim_info", "get_usd_layer_stack"}:
        tags.update({"usd", "feature:pxr"})
    if name in {"get_top_network_status", "analyze_top_dependencies", "list_top_work_items", "get_top_errors"}:
        tags.update({"pdg", "feature:pdg"})
    return tags


def _infer_concurrency_safe(name: str) -> bool:
    """Infer if a tool can be safely run concurrently."""
    return name in _READONLY_TOOLS or name in _CONCURRENCY_SAFE_TOOLS


def _infer_risk_level(name: str, policy=None) -> str:
    """Infer risk level for policy and UI display."""
    snapshot = policy if policy is not None else get_security_policy()
    if snapshot.error:
        return "high"
    if name in snapshot.tools["risk_overrides"]:
        return snapshot.tools["risk_overrides"][name]
    if name in snapshot.tools["destructive_tools"] or name in snapshot.tools["code_exec_tools"]:
        return "high"
    if name in _READONLY_TOOLS:
        return "low"
    return "normal"


# ─────────────────────────────────────────────
# 工具检索
# ─────────────────────────────────────────────

@lru_cache(maxsize=128)
def _intent_pattern(words):
    parts = []
    for word in words:
        term = re.escape(word.lower())
        if word.isascii():
            term = r"\b" + term + ("" if word.endswith("_") else r"(?:s|es|ed|d|ing)?\b")
        parts.append(term)
    return re.compile("|".join(parts)) if parts else None


# Translate domain vocabulary to identifier components, never directly to tools.
_DOMAIN_WORDS = {
    "几何": "geometry", "图元": "primitive", "点属性": "point", "点数": "geometry 数量",
    "包围盒": "bbox geometry", "场景": "scene", "快照": "snapshot", "选中": "selection",
    "连线": "connection", "接线": "connection", "连接": "connection",
    "参数": "parameter", "引用": "reference", "依赖": "dependencies",
    "图层": "layer", "堆栈": "stack", "工作项": "work item", "错误": "error",
    "失败": "error", "报错": "error", "风险": "risk", "多帧": "frame", "跨帧": "frame",
    "概要": "summary", "摘要": "summary", "属性": "attribute",
    "节点": "node", "性能": "perf", "相机": "camera", "视口": "viewport",
    "输入": "input", "输出": "output", "端口": "port", "缓存": "cache",
    "脚本": "python", "文档": "doc", "记忆": "memory", "布局": "layout",
    "工程": "hip", "网络框": "network box", "显示标记": "display flag", "渲染": "render",
    "截图": "capture", "几何点": "point", "颜色": "color", "表达式": "expression",
}
_ACTIONS = {
    "删除": "delete", "删掉": "delete", "移除": "remove", "保存": "save",
    "创建": "create", "新建": "create", "修改": "set", "设置": "set",
    "执行": "execute", "运行": "run", "联网": "web", "截图": "capture",
    "脚本": "python", "改动": "set", "写入": "set", "删": "delete",
    "记住": "remember", "烹饪": "cook", "连接": "connect", "连线": "connect",
    "接线": "connect", "断开": "disconnect",
}
WIRE_INTENT = re.compile(
    r'接起来|连起来|接到|连到|接上(?!次)|(?:连|接)一下.{0,16}?(?:节点|sop|/obj/)|'
    r'(?:节点|(?<![a-z0-9_])sop(?![a-z0-9_])|/obj/).{0,36}?(?:连|接|拉|牵)一?[条根]线', re.I)
_ACTION_WORDS = frozenset(_ACTIONS.values()) | {"shell", "undo", "rename"}
_NEGATION = re.compile(
    r"不要|不用|不想|不许|禁止|先不|暂不|无需|(?<!能)不能|勿|不需要|排除|"
    r"(?<![分特识区类级])别(?=再|用|运行|执行|动|创建|删|改|调|保存|写|给|把|接|连|\s*[a-z])|"
    r"不(?=删|改|执行|保存|创建|运行|连接|接线|连线|断开)|"
    r"\b(?:do not|don['’]t|no|not|without|except|avoid|exclude|never)\b", re.ASCII)
_CLAUSE = re.compile(
    r"[，,](?!\s*[a-z]\w*_\w+\s*(?:[，,。；;！!?？\n.]|$))|[。；;！!?？\n]|"
    r"但|(?=只[查看读要]|仅[查看需])|改为|\b(?:but|instead|(?<!read[ -])only)\b", re.ASCII)
_TERMS = re.compile(r"[a-z0-9_]+|[\u3400-\u9fff]+")
_STOP_WORDS = frozenset(
    "the and for from with to of is me please do use an on it "
    "一下 帮我 请帮 能否 可以 想要 如何 需要 当前 获取 读取 查看 查询 检查 想知 知道 一个".split()
)
_GENERIC = frozenset(
    "check show find create make list get read use look what how are you my your "
    "this that please only just help 查看 看看 推荐 创建 新建 整理 分析 查询 检查 "
    "一个 一份 列出 帮我 这个 一下 给我 当前 可以 如何 信息 详细 需要 获取".split()
)


def _discovery_evidence(terms):
    """A request verb or an incidental two-character overlap is not a subject."""
    for word in terms:
        if word in _GENERIC:
            continue
        if word.isascii() or word in _DOMAIN_WORDS:
            yield word
        elif len(word) >= 3 and word[:2] not in _GENERIC and word[-2:] not in _GENERIC:
            yield word


def _query_parts(text):
    """Remove negative clauses before matching intent or expanding identifiers."""
    if not _NEGATION.search(text):
        return text, set()
    positive, excluded = [], set()
    for clause in _CLAUSE.split(text):
        match = _NEGATION.search(clause)
        if not match:
            positive.append(clause)
            continue
        positive.append(clause[:match.start()])
        negative = clause[match.end():]
        # An explicit identifier may be followed by a new positive command.
        target = re.match(
            r"\s*((?:使用|用)?(?:[a-z]\w*_\w+|脚本))\s*((?:(?:show|list|find|read|check)\b|查看|查询|检查).*)",
            negative, re.ASCII)
        if target:
            negative, rest = target.groups()
            positive.append(rest)
        excluded.update(word for word in _TERMS.findall(negative) if word.isascii())
        excluded.update(action for word, action in _ACTIONS.items() if word in negative)
        if WIRE_INTENT.search(negative):
            excluded.add("connect")
    return " ".join(positive).strip(), excluded


def _query_terms(text):
    terms = set()
    for token in _TERMS.findall(text):
        if token.isascii():
            if len(token) > 1:
                terms.add(token)
        else:
            # Overlapping words also work for unknown plugin descriptions.
            for width in (2, 3):
                terms.update(token[i:i + width] for i in range(len(token) - width + 1))
    for phrase, equivalents in _DOMAIN_WORDS.items():
        if phrase in text:
            terms.update(equivalents.split())
    return terms - _STOP_WORDS


_READ_ONLY = re.compile(r"只读|仅查|只查|只看|只需查|\bread[ -]?only\b", re.ASCII)


def _wiring_request(text):
    return WIRE_INTENT.search(text) and not re.search(r"取消|停止|暂停|(?<![分特识区类级])别", text)


@lru_cache(maxsize=512)
def _search_fields(name, description, tags):
    """Only immutable metadata is cached. Edits to plugin schemas change the key."""
    identifier = name.lower()
    description = description.lower()
    components = set(identifier.split("_"))
    singular = {part[:-1] for part in components if part.endswith("s")}
    haystack = " ".join((identifier, description, " ".join(sorted(tags))))
    title = description.split("。", 1)[0]
    title_words = frozenset(re.findall(r"[a-z0-9_]+", title))
    return identifier, frozenset(components | singular), title, title_words, haystack


class ToolRegistry:
    """统一工具注册中心

    每个工具注册时需要：
      - name: 唯一标识
      - schema: OpenAI function calling schema
      - handler: 执行函数 (args: dict) -> dict，可为 None
      - source: "core" | "skill" | "plugin" | "user"
      - tags: set[str]  例如 {"readonly", "geometry", "network"}
      - modes: set[str]  例如 {"agent", "ask", "plan_planning", "plan_executing"}
    """

    def __init__(self, policy=None):
        self.policy = policy if policy is not None else get_security_policy()
        self._lock = threading.Lock()
        self._tools: Dict[str, ToolMeta] = {}       # name -> ToolMeta
        self._disabled_tools: Set[str] = set()       # 持久化禁用列表
        self._initialized = False
        self._intent_patterns = self._compile_intent_patterns()

    # ---------- 注册 / 注销 ----------

    def register(self, name: str, schema: dict,
                 handler: Optional[Callable] = None,
                 source: str = "core",
                 plugin_name: str = "",
                 tags: Optional[Set[str]] = None,
                 modes: Optional[Set[str]] = None,
                 enabled: bool = True,
                 concurrency_safe: bool = False,
                 risk_level: str = "normal",
                 runtime: str = "houdini",
                 requires_confirmation: bool = True,
                 path_kinds: Optional[Dict[str, str]] = None,
                 mutating: bool = False,
                 undo: bool = False,
                 cook_triggering: bool = False,
                 cook_before_read: bool = False,
                 cache_invalidation: bool = False,
                 execution_barrier: bool = False,
                 external_mcp_visible: bool = False):
        """注册工具"""
        if runtime not in {"houdini", "local"}:
            raise ToolRegistrationError(f"Unsupported tool runtime: {runtime}")
        resolved_path_kinds = dict(path_kinds or {})
        if any(kind not in {"node", "file"} for kind in resolved_path_kinds.values()):
            raise ToolRegistrationError("Tool path kinds must be 'node' or 'file'")
        schema_name = schema.get("function", {}).get("name") if isinstance(schema, dict) else None
        if not name or schema_name != name:
            raise ToolRegistrationError("Tool schema name must match registration name")
        with self._lock:
            current = self._tools.get(name)
            owner = (source, plugin_name)
            if current and (current.source, current.plugin_name) != owner:
                raise ToolRegistrationError(
                    f"Tool '{name}' is already owned by "
                    f"{current.plugin_name or current.source}; refusing owner {plugin_name or source}"
                )
            tags = tags or set()
            network_write = "network" in tags and "readonly" not in tags
            meta = ToolMeta(
                name=name,
                schema=schema,
                handler=handler,
                source=source,
                plugin_name=plugin_name,
                tags=tags,
                modes=modes or set(),
                enabled=enabled and (name not in self._disabled_tools),
                concurrency_safe=concurrency_safe,
                risk_level=risk_level,
                runtime=runtime,
                requires_confirmation=requires_confirmation,
                path_kinds=resolved_path_kinds,
                mutating=mutating or network_write,
                undo=undo or network_write,
                cook_triggering=cook_triggering,
                cook_before_read=cook_before_read,
                cache_invalidation=cache_invalidation or ("network" in tags and "readonly" in tags),
                execution_barrier=execution_barrier or name in _EXECUTION_BARRIER_TOOLS,
                external_mcp_visible=external_mcp_visible,
            )
            self._tools[name] = meta

    def unregister(self, name: str):
        """注销工具"""
        with self._lock:
            self._tools.pop(name, None)

    def unregister_by_source(self, source: str, plugin_name: str = ""):
        """按来源注销（可指定插件名）"""
        with self._lock:
            to_remove = [
                n for n, m in self._tools.items()
                if m.source == source and (not plugin_name or m.plugin_name == plugin_name)
            ]
            for n in to_remove:
                del self._tools[n]

    # ---------- 查询 ----------

    def validate_policy_references(self) -> bool:
        """Validate configured tool references after the core catalog is registered."""
        if self.policy.error:
            return False
        tools = self.policy.tools
        references = set(tools["risk_overrides"])
        for key in ("destructive_tools", "code_exec_tools", "scene_mutation_tools", "confirmation_tools"):
            references.update(tools[key])
        for names in tools["mode_tools"].values():
            references.update(names)
        for rule in tools["confirmation_rules"]:
            references.update(rule["tools"])
        with self._lock:
            known = set(self._tools) | _READONLY_TOOLS | _MUTATING_TOOLS | {"run_skill", "list_skills", "create_plan", "ask_question", "update_plan_step"}
        if references - known:
            self.policy = replace(self.policy, error="policy_unavailable")
            return False
        return True

    def get_tools_for_mode(self, mode: str, runtime: Optional[str] = None) -> List[dict]:
        """按模式获取工具 schema 列表（仅返回启用的工具）"""
        if self.policy.error:
            return []
        with self._lock:
            return [
                m.schema for m in self._tools.values()
                if m.enabled and mode in m.modes and (runtime is None or m.runtime == runtime)
            ]

    def get_non_core_tools_for_mode(self, mode: str) -> List[dict]:
        """返回指定模式下启用的插件、Skill 和用户工具 schema。"""
        with self._lock:
            return [
                meta.schema for meta in self._tools.values()
                if meta.enabled and mode in meta.modes and meta.source != "core"
            ]

    def get_executable_tool_names(self, mode: str, runtimes: Optional[Set[str]] = None) -> Set[str]:
        """Return the enabled tools reachable in ``mode`` and the current runtime."""
        allowed_runtimes = set(runtimes or {"houdini", "local"})
        with self._lock:
            return {
                meta.name for meta in self._tools.values()
                if meta.enabled and mode in meta.modes and meta.runtime in allowed_runtimes
            }

    def get_tool_schemas(self, names: Optional[List[str]] = None) -> List[dict]:
        """获取指定工具的 schema 列表（如 names 为 None 则返回全部启用的）"""
        selected = set(names) if names is not None else None
        with self._lock:
            return [m.schema for m in self._tools.values()
                    if m.enabled and (selected is None or m.name in selected)]

    def has_tool(self, name: str) -> bool:
        """检查工具是否已注册"""
        return name in self._tools

    def get_handler(self, name: str) -> Optional[Callable]:
        """获取工具的执行函数"""
        meta = self._tools.get(name)
        return meta.handler if meta else None

    def get_handler_for_execution(self, name: str, mode: str,
                                  runtime: str) -> Optional[Callable]:
        """Return a handler only when every execution constraint is satisfied."""
        with self._lock:
            meta = self._tools.get(name)
            if not meta or not meta.enabled or mode not in meta.modes:
                return None
            if meta.runtime != runtime:
                return None
            return meta.handler

    def authorize_dispatch(self, name: str, mode: str, runtime: str) -> Dict[str, Any]:
        """Authorize a dispatch against registration, enabled, mode and runtime facts."""
        if self.policy.error:
            return {"allowed": False, "error": "Security policy unavailable; execution denied"}
        with self._lock:
            meta = self._tools.get(name)
            if meta is None:
                return {"allowed": False, "error": f"工具未注册: {name}"}
            if not meta.enabled:
                return {"allowed": False, "error": f"工具已禁用: {name}"}
            if mode not in meta.modes:
                return {"allowed": False, "error": f"工具 {name} 不允许在 {mode} 模式执行"}
            if meta.runtime != runtime:
                return {"allowed": False, "error": f"工具 {name} runtime 不匹配"}
            return {"allowed": True, "meta": meta}

    def get_meta(self, name: str) -> Optional[ToolMeta]:
        """获取工具的完整元数据（含 risk_level / tags / modes 等）"""
        if self.policy.error:
            return None
        return self._tools.get(name)

    def inspect_contract(self, name: str) -> Optional[Dict[str, Any]]:
        """Return the public, serializable contract for one registered tool."""
        with self._lock:
            meta = self._tools.get(str(name or ""))
            if meta is None:
                return None
            contract = {
                "name": meta.name,
                "schema": meta.schema,
                "source": meta.source,
                "plugin_name": meta.plugin_name,
                "tags": sorted(meta.tags),
                "modes": sorted(meta.modes),
                "enabled": bool(meta.enabled),
                "concurrency_safe": bool(meta.concurrency_safe),
                "risk_level": meta.risk_level,
                "runtime": meta.runtime,
                "requires_confirmation": bool(meta.requires_confirmation),
                "path_kinds": dict(sorted(meta.path_kinds.items())),
                "mutating": bool(meta.mutating),
                "undo": bool(meta.undo),
                "cook_triggering": bool(meta.cook_triggering),
                "cook_before_read": bool(meta.cook_before_read),
                "cache_invalidation": bool(meta.cache_invalidation),
                "execution_barrier": bool(meta.execution_barrier),
                "external_mcp_visible": bool(meta.external_mcp_visible),
            }
            contract["contract_version"] = self._contract_hash(contract)
            return contract

    def search_contracts(
        self,
        query: str = "",
        mode: str = "",
        tags: Optional[Set[str]] = None,
        limit: int = 20,
        enabled_only: bool = False,
    ) -> List[Dict[str, Any]]:
        """Search public tool contracts without exposing executable handlers."""
        needle = str(query or "").strip().lower()
        required_tags = {str(tag).strip().lower() for tag in (tags or set()) if str(tag).strip()}
        bounded_limit = min(100, max(1, int(limit)))
        positive, excluded = _query_parts(needle)
        if needle and not positive:
            return []
        terms = _query_terms(positive)
        if _wiring_request(positive):
            terms.add("connect")
        evidence = set(_discovery_evidence(terms))
        read_only = _READ_ONLY.search(positive)
        intents = self.classify_intent(positive)
        intent_names = set().union(*(self._INTENT_TOOL_GROUPS.get(i, ()) for i in intents))
        # Rank cheap metadata first. Schemas remain mutable, so hash only the
        # current winners, without persisting a potentially stale contract.
        with self._lock:
            candidates = list(self._tools.items())
        results = []
        for name, meta in candidates:
            if enabled_only and not meta.enabled:
                continue
            if mode and mode not in meta.modes:
                continue
            if required_tags and not required_tags.issubset(meta.tags):
                continue
            if read_only and ("readonly" not in meta.tags or meta.mutating):
                continue
            if excluded and self._excluded_with_dependencies(name, excluded):
                continue
            score = int(name in intent_names)
            if needle:
                description = str(meta.schema.get("function", {}).get("description") or "")
                identifier, components, title, title_words, haystack = _search_fields(
                    name, description, frozenset(meta.tags))
                if positive == identifier:
                    score += 10000
                elif identifier in terms:
                    score += 1000
                elif positive in haystack and (positive in meta.tags or positive in title_words
                                                or " " in positive or not positive.isascii() and len(positive) >= 2):
                    score += 100
                # The tool name and lead sentence describe its purpose. Later
                # caveats often mention other tools, so they only break ties.
                matched = score >= 100
                for term in terms:
                    if term in components or (term.endswith("s") and term[:-1] in components):
                        score += 12
                        matched |= term in evidence
                    elif term in title:
                        score += 6
                        matched |= term in evidence and (not term.isascii() or term in title_words)
                    elif term in haystack:
                        score += 1
                if not matched:
                    continue
                if "readonly" in meta.tags and not meta.mutating:
                    score += 8 if "query" in intents else 2
            results.append((-score, name))
        results.sort()
        contracts = []
        for _, name in results:
            contract = self.inspect_contract(name)
            if contract is None or (enabled_only and not contract["enabled"]):
                continue
            if read_only and ("readonly" not in contract["tags"] or contract["mutating"]):
                continue
            if (mode and mode not in contract["modes"]) or not required_tags.issubset(contract["tags"]):
                continue
            contracts.append(contract)
            if len(contracts) == bounded_limit:
                break
        return contracts

    def contract_version(self, name: str) -> str:
        contract = self.inspect_contract(name)
        return str(contract.get("contract_version")) if contract is not None else "unknown"

    @staticmethod
    def _contract_hash(contract: Dict[str, Any]) -> str:
        payload = json.dumps(contract, ensure_ascii=True, sort_keys=True, separators=(",", ":"), default=str)
        return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def get_tool_names_for_mode(self, mode: str, runtime: Optional[str] = None) -> Set[str]:
        """Return enabled tool names for a mode without exposing schema internals."""
        with self._lock:
            return {
                meta.name for meta in self._tools.values()
                if meta.enabled and mode in meta.modes
                and (runtime is None or meta.runtime == runtime)
            }

    def get_execution_semantics(self, name: str, args=None) -> Optional[Dict[str, bool]]:
        """Return registered Houdini execution semantics, or None for unknown tools."""
        with self._lock:
            meta = self._tools.get(name)
            if meta is None:
                return None
            semantics = meta.execution_semantics()
            if args is not None and is_fx_observation(name, args):
                semantics.update(mutating=False, undo=False)
            return semantics

    def list_all(self) -> List[Dict[str, Any]]:
        """列出所有工具元数据（供 UI 显示）"""
        with self._lock:
            result = []
            for meta in self._tools.values():
                result.append({
                    "name": meta.name,
                    "source": meta.source,
                    "plugin_name": meta.plugin_name,
                    "tags": sorted(meta.tags),
                    "modes": sorted(meta.modes),
                    "enabled": meta.enabled,
                    "concurrency_safe": meta.concurrency_safe,
                    "risk_level": meta.risk_level,
                    "runtime": meta.runtime,
                    "mutating": meta.mutating,
                    "undo": meta.undo,
                    "cook_triggering": meta.cook_triggering,
                    "cook_before_read": meta.cook_before_read,
                    "cache_invalidation": meta.cache_invalidation,
                    "execution_barrier": meta.execution_barrier,
                    "external_mcp_visible": meta.external_mcp_visible,
                    "description": meta.schema.get("function", {}).get("description", "")[:120],
                })
            return sorted(result, key=lambda x: (x["source"], x["name"]))

    def build_streaming_executor_profile(self) -> Dict[str, Set[str]]:
        """Build runtime classification for StreamingToolExecutor.

        Returns enabled tool-name sets used by executor dispatch and cache policy.
        """
        live_reads = {
            "inspect_fx_controls", "visual_review", "capture_viewport", "capture_network",
            "get_operation_status", "list_operation_receipts", "search_memory",
        }
        static_reads = {
            "search_node_types", "semantic_search_nodes", "search_local_doc",
            "get_houdini_node_doc", "list_skills", "inspect_tool_contract",
            "search_tool_contracts", "read_tool_result", "build_pdg_expression",
        }
        with self._lock:
            enabled = {m.name: m for m in self._tools.values() if m.enabled}
            async_tools = {n for n, m in enabled.items() if "async" in m.tags}
            batch = {n for n, m in enabled.items() if "readonly" in m.tags} - async_tools
            dedup = batch - live_reads
            query_tags = {"readonly", "async", "system", "skill", "task"}
            queries = {n for n, m in enabled.items() if not query_tags.isdisjoint(m.tags)}
            invalidate = {n for n in batch if enabled[n].cache_invalidation}
            invalidate.update(n for n in dedup - static_reads if enabled[n].runtime == "houdini")
            invalidate.update(dedup & {"check_errors"})
            # The pre-registration fallback includes some additional tools.
            return {
                "dedup_tools": dedup,
                "async_tools": async_tools,
                "batch_readonly_tools": batch,
                "network_mutating_tools": {n for n, m in enabled.items() if m.mutating},
                "cache_invalidate_tools": invalidate,
                "history_query_tools": queries,
                "compression_query_tools": queries.copy(),
                "compression_operation_tools": enabled.keys() & (_DEFAULT_COMPRESSION_OPERATION_TOOLS - {"cook_sample_frames"}),
                "thinking_simple_success_tools": enabled.keys() & (_DEFAULT_THINKING_SIMPLE_SUCCESS_TOOLS - {"visual_review"}),
                "thinking_deep_tools": enabled.keys() & (_DEFAULT_THINKING_DEEP_TOOLS - {"cook_sample_frames"}),
                "loop_guidance_query_tools": enabled.keys() & _DEFAULT_LOOP_GUIDANCE_QUERY_TOOLS,
                "execution_barrier_tools": {n for n, m in enabled.items() if m.execution_barrier},
            }

    # ---------- 执行 ----------

    def execute(self, name: str, args: dict, mode: Optional[str] = None,
                runtime: Optional[str] = None) -> dict:
        """统一执行入口

        如果工具有 handler，直接调用。否则返回错误。
        注意：核心 Houdini 工具的 handler 为 None，由 MCP Client 分派。
        """
        meta = self._tools.get(name)
        if not meta:
            return {"success": False, "error": f"工具未注册: {name}"}
        if not meta.enabled:
            return {"success": False, "error": f"工具已禁用: {name}"}
        if mode is not None and mode not in meta.modes:
            return {"success": False, "error": f"工具 {name} 不允许在 {mode} 模式执行"}
        if runtime is not None and meta.runtime != runtime:
            return {"success": False, "error": f"工具 {name} runtime 不匹配"}
        if not meta.handler:
            return {"success": False, "error": f"工具 {name} 无 handler（由 MCP Client 分派）"}
        try:
            return meta.handler(args)
        except Exception as e:
            return {"success": False, "error": f"工具 {name} 执行失败: {e}\n{traceback.format_exc()[:500]}"}

    # ---------- 启用 / 禁用 ----------

    def set_enabled(self, name: str, enabled: bool):
        """设置工具启用/禁用状态"""
        with self._lock:
            meta = self._tools.get(name)
            if meta:
                meta.enabled = enabled
            if enabled:
                self._disabled_tools.discard(name)
            else:
                self._disabled_tools.add(name)

    def is_enabled(self, name: str) -> bool:
        """查询工具是否启用"""
        meta = self._tools.get(name)
        return meta.enabled if meta else False

    def load_disabled_from_config(self, disabled_list: List[str]):
        """从配置文件加载禁用列表"""
        with self._lock:
            self._disabled_tools = set(disabled_list)
            for name, meta in self._tools.items():
                meta.enabled = name not in self._disabled_tools

    def get_disabled_tools(self) -> List[str]:
        """获取当前禁用列表"""
        return sorted(self._disabled_tools)

    def save_disabled_to_config(self):
        """将禁用列表保存到 plugins.json"""
        try:
            from .hooks import _plugin_config, _save_plugin_config
            _plugin_config["disabled_tools"] = sorted(self._disabled_tools)
            _save_plugin_config()
        except Exception as e:
            print(f"[ToolRegistry] 保存禁用列表失败: {e}")

    # ---------- 核心工具批量注册 ----------

    def register_core_tools(self, houdini_tools: List[dict]):
        """将 HOUDINI_TOOLS 列表批量注册为核心工具

        handler 为 None — 核心工具由 MCP Client 通过 _TOOL_DISPATCH 分派。
        """
        registered_names = []
        try:
            for tool_def in houdini_tools:
                name = tool_def.get("function", {}).get("name", "")
                if not name:
                    continue
                tags = _infer_tags(name)
                self.register(
                    name=name,
                    schema=tool_def,
                    handler=None,
                    source="core",
                    tags=tags,
                    modes=_infer_modes(name, self.policy),
                    concurrency_safe=_infer_concurrency_safe(name),
                    risk_level=_infer_risk_level(name, self.policy),
                    runtime="local" if name in _LOCAL_RUNTIME_TOOLS else "houdini",
                    requires_confirmation=name in self.policy.tools.get("confirmation_tools", ()),
                    path_kinds=_infer_path_kinds(tool_def),
                    mutating=name in _MUTATING_TOOLS,
                    # HOM cannot traverse the history while a group is open.
                    undo=name in _MUTATING_TOOLS and name != "undo_redo",
                    cook_triggering=name in _COOK_TRIGGERING_TOOLS,
                    cook_before_read=name in _COOK_BEFORE_READ_TOOLS,
                    external_mcp_visible=name in _EXTERNAL_MCP_VISIBLE_TOOLS,
                )
                registered_names.append(name)
        except Exception:
            with self._lock:
                for name in registered_names:
                    meta = self._tools.get(name)
                    if meta is not None and meta.source == "core":
                        self._tools.pop(name, None)
            raise
        self._initialized = True

    # ---------- 意图感知工具过滤 ----------

    # 工具按功能分组
    _INTENT_TOOL_GROUPS: Dict[str, Set[str]] = {
        'base': {
            'get_network_structure', 'read_selection', 'search_tool_contracts',
            # 大结果折叠后只能靠 read_tool_result 读回；回执工具用于超时后的状态确认
            'read_tool_result', 'get_operation_status', 'list_operation_receipts',
        },
        'query': {
            'get_network_structure', 'get_parameter_schema', 'inspect_node', 'get_node_connections',
            'suggest_connection', 'preview_node_operation', 'validate_node_network', 'find_nodes',
            'get_geometry_summary', 'get_geometry_points', 'get_geometry_primitives',
            'temporary_auto_validate_geometry', 'get_scene_snapshot',
            'verify_network', 'read_selection',
            'search_memory',
            'capture_viewport',
        },
        'create': {
            'create_node', 'create_nodes_batch', 'create_wrangle_node',
            'create_object_merges_batch', 'connect_nodes', 'copy_node', 'create_named_null',
            'verify_network', 'visual_review',
        },
        'visual': {
            'visual_review', 'capture_network', 'visual_trial',
        },
        'camera': {
            'set_viewport_camera', 'capture_viewport', 'get_parameter_schema', 'set_node_parameter',
        },
        'connection': {
            'get_node_connections', 'suggest_connection',
            'preview_node_operation', 'connect_nodes', 'disconnect_nodes',
        },
        'parameter': {
            'get_parameter_schema', 'inspect_node',
            'find_parameter_references', 'list_multiparm_instances',
            'set_node_parameter', 'set_parameter_expression', 'batch_set_parameters',
            'set_parameter_reference', 'upsert_spare_parameter',
            'insert_multiparm_instance', 'remove_multiparm_instance',
        },
        'parameter_ui': {
            'get_parameter_schema', 'inspect_node', 'upsert_spare_parameter',
            'execute_python',
        },
        'flags': {
            'inspect_node', 'preview_node_operation', 'set_node_flags', 'set_update_mode',
            'validate_node_network',
        },
        'validate': {
            'inspect_node', 'get_node_connections', 'validate_node_network',
            'check_errors',
            'verify_network', 'get_geometry_summary', 'temporary_auto_validate_geometry',
        },
        'cook': {
            'inspect_node', 'cook_node', 'check_errors', 'verify_network', 'validate_node_network',
            'cook_sample_frames', 'inspect_frame_range_risk',
        },
        'null': {
            'create_named_null', 'get_node_connections', 'suggest_connection',
            'preview_node_operation', 'validate_node_network',
        },
        'modify': {
            'set_node_parameter', 'set_parameter_expression', 'batch_set_parameters',
            'upsert_spare_parameter', 'set_node_flags', 'set_update_mode',
            'visual_review',
        },
        'operation': {
            'get_network_structure', 'inspect_node', 'get_parameter_schema',
            'get_node_connections', 'suggest_connection',
            'preview_node_operation', 'validate_node_network',
            'set_node_parameter', 'batch_set_parameters', 'set_node_flags',
            'connect_nodes', 'disconnect_nodes', 'delete_node', 'rename_node',
            'layout_nodes', 'verify_network',
        },
        'delete': {
            'delete_node', 'rename_node',
            'preview_node_operation', 'get_node_connections', 'get_network_structure',
        },
        'code': {
            'run_isolated_probe', 'execute_python', 'execute_shell', 'inspect_python',
        },
        'search': {
            'web_search', 'fetch_webpage', 'search_local_doc',
            'search_node_types', 'semantic_search_nodes',
            'find_nodes', 'inspect_node', 'get_node_connections', 'suggest_connection',
            'preview_node_operation', 'validate_node_network', 'get_scene_snapshot', 'get_houdini_node_doc',
            'search_memory',
        },
        'memory_write': {
            'remember_memory',
            'search_memory',
        },
        'layout': {
            'layout_nodes', 'create_network_box', 'add_nodes_to_box',
            'set_network_box_comment', 'preview_layout_nodes', 'capture_network', 'set_node_position',
        },
        'usd': {
            'get_usd_prim_info', 'get_usd_layer_stack',
        },
        'pdg': {
            'get_top_network_status', 'analyze_top_dependencies', 'list_top_work_items',
            'get_top_errors', 'build_pdg_expression',
        },
        'tools': {
            'inspect_tool_contract', 'search_tool_contracts',
        },
        'task': {
            'add_todo', 'update_todo',
        },
        'perf': {
            'perf_start_profile', 'perf_stop_and_report',
        },
        'file': {
            'save_hip', 'undo_redo',
        },
    }

    # 意图关键词（中英文）。英文按整词（可带 s/es/ed/ing）匹配，中文按子串匹配，大小写不敏感。
    _INTENT_KEYWORDS: Dict[str, List[str]] = {
        'query': ['what', 'show', 'list', 'check', 'look', 'display', 'view', 'see',
                  '查看', '检查', '分析', '看看', '显示', '状态', '有什么', '哪些'],
        'create': ['create', 'build', 'make', 'add', 'generate', 'construct',
                   '创建', '搭建', '添加', '生成', '新建', '建立', '建一', '建个', '制作', '新增'],
        'visual': ['visual', 'viewport', 'screenshot', 'modeling', 'modelling',
               'material', 'lighting', 'camera', 'composition', 'lookdev', 'scatter', 'terrain',
               '视觉', '验收', '视口', '截图', '建模', '材质', '灯光', '相机', '构图', '散布', '地形'],
        'camera': ['camera', 'lens', 'focal', '相机', '镜头', '焦距', '自由视图'],
        'connection': ['connect', 'disconnect', 'wire', 'input', 'output', 'link',
                       '连接', '接线', '断开', '输入', '输出', '端口', '插到'],
        'parameter': ['parameter', 'parm', 'param', 'value', 'menu', 'tuple',
                      '参数', '取值', '菜单', '数值'],
        'parameter_ui': ['spare parameter', 'parmtemplate', 'parameter interface',
                 'folder set', 'multiparm', 'ramp parameter',
                 '备用参数', '自定义参数', '参数界面', '参数模板',
                 '文件夹参数', '多参数', '渐变参数'],
        'flags': ['flag', 'display flag', 'render flag', 'bypass', 'template', 'lock',
                  '显示标志', '渲染标志', '旁路', '模板', '锁定', '选中'],
        'validate': ['validate', 'verify', 'diagnose', 'error', 'warning', 'issue', 'problem',
                     '验证', '校验', '诊断', '错误', '警告', '问题'],
        'cook': ['cook', 'recook', 'cache', 'bake',
                 '烹饪', '缓存', '重新计算'],
        'null': ['null', 'out null', 'output null', 'named null', 'OUT_', 'IN_', 'CTRL_', 'CACHE_',
                 '空节点', '输出空节点', '命名null'],
        'modify': ['change', 'set', 'modify', 'update', 'adjust', 'tweak',
                   '修改', '设置', '调整', '更改', '改成', '改为', '变成', '变更'],
        'delete': ['delete', 'remove', 'destroy', 'rename',
                   '删除', '删掉', '移除', '销毁', '清除', '重命名', '改名'],
        'operation': ['apply', 'implement', 'optimize', 'fix', 'repair', 'cleanup', 'clean up',
                      '应用', '落实', '优化', '修复', '执行优化', '清理', '简化'],
        'code': ['python', 'script', 'code', 'vex', 'wrangle',
                  '脚本', '代码'],
        'search': ['search', 'find', 'where', 'document', 'doc', 'web', 'online',
                   'memory', 'recall',
                   '搜索', '查找', '文档', '网上', '在线',
                   '记忆', '回忆', '偏好', '历史'],
        'memory_write': ['记住', '记下来', '保存为长期记忆', 'remember this', 'save this'],
        'layout': ['layout', 'organize', 'arrange', 'position', 'move',
                   '排列', '布局', '整理', '位置', '分组', '移动节点', '节点图', '网络图'],
        'usd': ['usd', 'lop', 'solaris', 'stage', 'prim', 'layer stack',
                'usd 场景', '图层'],
        'pdg': ['pdg', 'tops', 'topnet', 'work item', 'workitem', '工作项'],
        'tools': ['tool contract', '工具合同', '工具契约', '工具定义'],
        'perf': ['performance', 'profile', 'benchmark', 'speed', 'slow',
                 '性能', '速度', '慢', '优化'],
        'file': ['save', 'undo', 'redo', '保存', '撤销', '重做'],
    }

    _DEFAULT_INTENT_GROUPS = frozenset({'base', 'task'})

    _TOOL_DEPENDENCIES: Dict[str, Set[str]] = {
        'connect_nodes': {'get_node_connections', 'suggest_connection', 'preview_node_operation'},
        'disconnect_nodes': {'get_node_connections', 'preview_node_operation'},
        'set_node_parameter': {'inspect_node', 'get_parameter_schema'},
        'batch_set_parameters': {'inspect_node', 'get_parameter_schema'},
        'upsert_spare_parameter': {'inspect_node', 'get_parameter_schema'},
        'set_node_flags': {'inspect_node', 'preview_node_operation', 'validate_node_network'},
        'create_node': {'get_network_structure', 'search_node_types'},
        'create_nodes_batch': {'get_network_structure', 'search_node_types', 'verify_network'},
        'create_object_merges_batch': {'get_network_structure'},
        'create_wrangle_node': {'get_network_structure', 'get_houdini_node_doc'},
        'create_named_null': {'get_node_connections', 'suggest_connection', 'preview_node_operation', 'validate_node_network'},
        'layout_nodes': {'get_network_structure'},
        'cook_node': {'inspect_node', 'verify_network'},
        'copy_node': {'inspect_node', 'get_network_structure'},
        'save_hip': {'get_scene_snapshot'},
    }

    @classmethod
    def _compile_intent_patterns(cls) -> Dict[str, Any]:
        # Share immutable patterns only; a subclass or edited vocabulary gets a new key.
        return {intent: _intent_pattern(tuple(words)) for intent, words in cls._INTENT_KEYWORDS.items()}

    def classify_intent(self, user_message: str) -> Set[str]:
        """根据用户消息关键词推断意图类别

        Returns:
            命中的意图集合，如 {'query', 'create'}
        """
        if not user_message:
            return set()
        msg_lower = user_message.lower()
        return {
            intent for intent, pattern in self._intent_patterns.items()
            if pattern is not None and pattern.search(msg_lower)
        }

    def _excluded_with_dependencies(self, name, excluded):
        candidates = self._expand_tool_dependencies({name}) if name in self._TOOL_DEPENDENCIES else (name,)
        for candidate in candidates:
            identifier = candidate.lower()
            if identifier in excluded or any(part in excluded and part in _ACTION_WORDS
                                              for part in identifier.split("_")):
                return True
        return False

    def _expand_tool_dependencies(self, tool_names: Set[str]) -> Set[str]:
        """Add helper tools that make selected write tools safer to call."""
        expanded = set(tool_names)
        pending = list(tool_names)
        while pending:
            name = pending.pop()
            for dep in self._TOOL_DEPENDENCIES.get(name, set()):
                if dep not in expanded:
                    expanded.add(dep)
                    pending.append(dep)
        return expanded

    @staticmethod
    def hom_route(message):
        """Recommend a workflow only. Tool permissions and confirmations are unchanged."""
        text = message.lower()
        if re.search(r'隔离|独立测试|临时场景|沙盒|hython|isolated|sandbox|hom_chain|试参|参数搜索', text):
            return 'probe'
        if re.search(r'(?<![a-z0-9_])hom(?![a-z0-9_])|hou\.node|parmtemplategroup', text):
            return 'hom'
        writes = re.search(r'创建|生成|搭建|构造|修改|设置|替换|调整|重建|改成|改造|开发|build|generate|create|modify|edit|replace', text)
        complex_edit = re.search(
            r'循环|逐个|根据.{0,16}(?:分别|不同|条件)|按.{0,12}分别|跨网络|递归|每个.{0,12}不同|'
            r'(?:完整|复杂).{0,16}(?:网络|节点链|系统|流程)|(?:pyro|flip|rbd).{0,8}(?:网络|系统|解算)|'
            r'(?<![a-z0-9_])hda(?![a-z0-9_])|conditional|recursiv|per.node|different values|entire network', text)
        if writes and (complex_edit or any(int(n) > 25 for n in re.findall(
                r'(?<!\d)(\d{1,6})\s*(?:个)?\s*(?:节点|nodes?)', text))):
            return 'hom'
        from .artist_intent import is_artist_request
        if is_artist_request(text):
            return 'artist'
        return 'native'

    def select_tools_for_request(self, user_message: str, mode: str = 'agent',
                                 extra_names: Optional[Iterable[str]] = None) -> List[dict]:
        """Classify a user request and return the smallest useful tool schema set."""
        message = (user_message or "").lower()
        mentioned = {name for name in self.get_tool_names_for_mode(mode)
                     if re.search(r"(?<![a-z0-9_])" + re.escape(name.lower()) + r"(?![a-z0-9_])", message)}
        if re.search(r'隔离验证|独立验证|后台验证|hython|isolated probe|临时场景|试参|调参实验|参数搜索|sop_search|parameter search|vex|hda', message):
            mentioned.add('run_isolated_probe')
        route = self.hom_route(message.split("\n\n", 1)[0])
        if route == 'hom':
            mentioned.update({'execute_python', 'get_parameter_schema', 'inspect_node',
                              'get_network_structure', 'verify_network', 'check_errors'})
        elif route == 'probe':
            mentioned.add('run_isolated_probe')
        from .fx_direction import direction
        if direction(message.split("\n\n", 1)[0]):
            mentioned.update({'inspect_frame_range_risk', 'cook_sample_frames', 'inspect_node',
                              'get_geometry_summary', 'capture_viewport', 'visual_review', 'execute_python',
                              'fx_versions', 'build_fx_branch', 'preview_fx_motion'})
        from .artist_intent import is_artist_request
        if is_artist_request(message.split("\n\n", 1)[0]):
            mentioned.update({'inspect_fx_controls', 'get_parameter_schema', 'build_fx_branch', 'fx_versions', 'preview_fx_motion', 'revise_fx_layer', 'preview_fx_versions', 'build_fx_study'})
        if re.search(r'跨帧|多帧|视觉调参|视觉对比|对比效果|视觉迭代|观察效果|视觉试验|visual trial|visual_trial|compare variants|flicker', message):
            mentioned.update({'visual_trial', 'get_parameter_schema', 'inspect_frame_range_risk', 'set_node_parameter'})
        if re.search(r'跨帧|跳变|闪烁|断帧|多帧检查|fx_review|flicker|frame.to.frame', message):
            mentioned.update({'cook_sample_frames', 'inspect_frame_range_risk'})
        return self.get_tools_for_intent(
            self.classify_intent(user_message or ""), mode=mode, extra_names=mentioned | set(extra_names or ())
        )

    def get_tools_for_intent(self, intents: Set[str], mode: str = 'agent',
                             extra_names: Optional[Iterable[str]] = None) -> List[dict]:
        """根据意图集获取相关工具 schema

        始终包含 'base' 和 'task' 组，额外包含匹配意图的工具组。
        extra_names 为调用方要求保留的工具（如本会话已暴露/已调用过的）。
        只返回该 mode 下允许且启用的工具。
        """
        if self.policy.error:
            return []
        # 始终包含基础工具组
        active_groups = set(self._DEFAULT_INTENT_GROUPS) | intents

        # 收集目标工具名集合
        target_names: Set[str] = set()
        for group in active_groups:
            target_names |= self._INTENT_TOOL_GROUPS.get(group, set())
        # Skill 元工具始终可用：skill 通过 run_skill/list_skills 暴露（非独立工具），
        # 不属于任何意图组，必须显式纳入，否则会被意图过滤剔除。
        target_names |= {'run_skill', 'list_skills'}
        if mode == 'plan_planning':
            target_names |= {'create_plan', 'ask_question'}
        elif mode == 'plan_executing':
            target_names.add('update_plan_step')
        target_names |= set(extra_names or ())
        target_names = self._expand_tool_dependencies(target_names)

        # 过滤：必须在指定 mode 中且启用
        with self._lock:
            result = []
            for meta in self._tools.values():
                if not meta.enabled:
                    continue
                if mode not in meta.modes:
                    continue
                if meta.name in target_names:
                    result.append(meta.schema)
            return result

    def is_tool_allowed_in_mode(self, tool_name: str, mode: str) -> bool:
        """检查工具是否被允许在指定模式下使用"""
        meta = self._tools.get(tool_name)
        if not meta:
            return False
        return meta.enabled and mode in meta.modes

    @property
    def initialized(self) -> bool:
        return self._initialized


# ─────────────────────────────────────────────
# 全局单例
# ─────────────────────────────────────────────

_instance: Optional[ToolRegistry] = None
_instance_lock = threading.Lock()


def get_tool_registry() -> ToolRegistry:
    """获取 ToolRegistry 全局单例"""
    global _instance
    if _instance is None:
        with _instance_lock:
            if _instance is None:
                _instance = ToolRegistry()
    return _instance
