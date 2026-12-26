# -*- coding: utf-8 -*-
"""Houdini 核心操作层 - 供 server.py 和 client.py 共享的底层 Houdini API 封装。

架构说明：
    server.py  → 面向外部 MCP 客户端（通过 HTTP），返回 {status, message, data}
    client.py  → 面向内部 AI Agent（直接 Python 调用），返回 {success, result, error}

    本模块提供底层 Houdini 操作函数，无格式化封装。
    两个上层模块通过适配层调用本模块并自行格式化返回值。
"""

from __future__ import annotations

from itertools import combinations
from math import isfinite
from typing import Any, Dict, List, Optional, Tuple

try:
    import hou  # type: ignore
except Exception:
    hou = None  # type: ignore


def hou_available() -> bool:
    """检查 Houdini API 是否可用"""
    return hou is not None


def resolve_node(path: str) -> Optional[Any]:
    """通过路径获取节点，失败返回 None"""
    if hou is None:
        return None
    try:
        return hou.node(path)
    except Exception:
        return None


def create_node(parent_path: str, node_type: str, node_name: str = "") -> Tuple[bool, str, Optional[Any]]:
    """创建节点
    
    Returns:
        (success, message, node_or_None)
    """
    if hou is None:
        return False, "Houdini 环境不可用", None
    parent = hou.node(parent_path)
    if not parent:
        return False, f"父节点 {parent_path} 不存在", None
    try:
        node = parent.createNode(node_type, node_name or None)
        return True, f"已创建节点 {node.path()}", node
    except Exception as e:
        return False, f"创建节点失败: {e}", None


def delete_node(node_path: str) -> Tuple[bool, str]:
    """删除节点"""
    if hou is None:
        return False, "Houdini 环境不可用"
    node = hou.node(node_path)
    if not node:
        return False, f"节点 '{node_path}' 不存在"
    try:
        node.destroy()
        return True, f"已删除节点 '{node_path}'"
    except Exception as e:
        return False, f"删除失败: {e}"


def connect_nodes(output_path: str, input_path: str, input_index: int = 0) -> Tuple[bool, str]:
    """连接两个节点"""
    if hou is None:
        return False, "Houdini 环境不可用"
    output_node = hou.node(output_path)
    input_node = hou.node(input_path)
    if output_node is None:
        return False, f"输出节点 '{output_path}' 不存在"
    if input_node is None:
        return False, f"输入节点 '{input_path}' 不存在"
    max_inputs = input_node.type().maxNumInputs()
    if input_index < 0 or input_index >= max_inputs:
        return False, f"输入端口索引 {input_index} 无效 (有效范围 0~{max_inputs - 1})"
    try:
        input_node.setInput(input_index, output_node, 0)
        return True, f"已连接 {output_path} -> {input_path}[{input_index}]"
    except Exception as e:
        return False, f"连接失败: {e}"


def _collect_related_layout_paths(seed_nodes: List[Any], max_nodes: int = 48) -> List[str]:
    """Collect a bounded same-parent connected component for local tidy layout."""
    if not seed_nodes:
        return []
    parent = None
    for node in seed_nodes:
        if node is not None:
            parent = node.parent()
            break
    if parent is None:
        return []

    queue = [node for node in seed_nodes if node is not None and node.parent() == parent]
    seen: set = set()
    paths: List[str] = []

    while queue and len(paths) < max_nodes:
        node = queue.pop(0)
        try:
            path = node.path()
        except Exception:
            continue
        if path in seen:
            continue
        seen.add(path)
        paths.append(path)

        neighbors = []
        try:
            neighbors.extend([inp for inp in (node.inputs() or []) if inp is not None])
        except Exception:
            pass
        try:
            neighbors.extend([out for out in (node.outputs() or []) if out is not None])
        except Exception:
            pass
        for neighbor in neighbors:
            try:
                if neighbor.parent() == parent and neighbor.path() not in seen:
                    queue.append(neighbor)
            except Exception:
                continue

    return paths


def set_parameter(node_path: str, param_name: str, value: Any) -> Tuple[bool, str]:
    """设置节点参数"""
    if hou is None:
        return False, "Houdini 环境不可用"
    node = hou.node(node_path)
    if not node:
        return False, f"节点 '{node_path}' 不存在"
    parm = node.parm(param_name)
    if parm is None:
        # 尝试 parmTuple
        pt = node.parmTuple(param_name)
        if pt is not None:
            try:
                pt.set(value)
                return True, f"已设置 {node_path}/{param_name} = {value}"
            except Exception as e:
                return False, f"设置失败: {e}"
        return False, f"参数 '{param_name}' 不存在"
    try:
        parm.set(value)
        return True, f"已设置 {node_path}/{param_name} = {value}"
    except Exception as e:
        return False, f"设置失败: {e}"


def get_node_info(node_path: str) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """获取节点信息"""
    if hou is None:
        return False, "Houdini 环境不可用", None
    node = hou.node(node_path)
    if not node:
        return False, f"节点 '{node_path}' 不存在", None
    info = {
        "type": node.type().name(),
        "path": node.path(),
        "inputs": [i.path() for i in node.inputs() if i],
        "outputs": [o.path() for o in node.outputs() if o],
    }
    return True, "查询成功", info


def disconnect_nodes(node_path: str, input_index: Optional[int] = None) -> Tuple[bool, str]:
    """断开节点的一个或全部输入连接

    Args:
        node_path:   目标节点完整路径
        input_index: 要断开的输入端口索引；None 表示断开所有输入

    Returns:
        (success, message)
    """
    if hou is None:
        return False, "Houdini 环境不可用"
    node = hou.node(node_path)
    if not node:
        return False, f"节点 '{node_path}' 不存在"
    try:
        max_inputs = node.type().maxNumInputs()
        if input_index is not None:
            if input_index < 0 or input_index >= max_inputs:
                return False, f"输入端口索引 {input_index} 无效 (有效范围 0~{max_inputs - 1})"
            node.setInput(input_index, None)
            return True, f"已断开 {node_path}[{input_index}] 的输入连接"
        else:
            disconnected = []
            for i in range(max_inputs):
                if node.input(i) is not None:
                    node.setInput(i, None)
                    disconnected.append(i)
            if disconnected:
                return True, f"已断开 {node_path} 的全部输入连接（端口: {disconnected}）"
            return True, f"节点 {node_path} 无活跃输入连接，无需操作"
    except Exception as e:
        return False, f"断开连接失败: {e}"


def set_node_flags(
    node_path: str,
    bypass: Optional[bool] = None,
    template: Optional[bool] = None,
    lock: Optional[bool] = None,
) -> Tuple[bool, str]:
    """设置节点的 bypass / template / lock 标志

    Args:
        node_path: 节点完整路径
        bypass:    True=绕过节点（节点变灰，数据透传），False=取消绕过
        template:  True=设为模板节点（橙色），False=取消模板
        lock:      True=锁定节点（防止修改），False=解锁

    Returns:
        (success, message)
    """
    if hou is None:
        return False, "Houdini 环境不可用"
    node = hou.node(node_path)
    if not node:
        return False, f"节点 '{node_path}' 不存在"
    if bypass is None and template is None and lock is None:
        return False, "至少需要指定一个标志（bypass / template / lock）"
    try:
        applied = []
        if bypass is not None and hasattr(node, 'bypass'):
            node.bypass(bypass)
            applied.append(f"bypass={'on' if bypass else 'off'}")
        if template is not None and hasattr(node, 'setTemplateFlag'):
            node.setTemplateFlag(template)
            applied.append(f"template={'on' if template else 'off'}")
        if lock is not None and hasattr(node, 'setHardLocked'):
            node.setHardLocked(lock)
            applied.append(f"lock={'on' if lock else 'off'}")
        if applied:
            return True, f"已设置 {node_path}: {', '.join(applied)}"
        return False, f"节点类型 {node.type().name()} 不支持请求的标志"
    except Exception as e:
        return False, f"设置标志失败: {e}"


def set_display_flag(node_path: str) -> Tuple[bool, str]:
    """设置节点显示标志"""
    if hou is None:
        return False, "Houdini 环境不可用"
    node = hou.node(node_path)
    if not node:
        return False, f"节点 '{node_path}' 不存在"
    try:
        node.setDisplayFlag(True)
        node.setRenderFlag(True)
        return True, f"已设置 {node_path} 为显示节点"
    except Exception as e:
        return False, f"设置失败: {e}"


def check_errors(node_path: Optional[str] = None) -> Tuple[bool, str, List[str]]:
    """检查节点错误"""
    if hou is None:
        return False, "Houdini 环境不可用", []
    if node_path:
        node = hou.node(node_path)
        if not node:
            return False, f"节点 '{node_path}' 不存在", []
        errors = node.errors() or []
        return True, ("存在错误" if errors else "无错误"), errors
    else:
        error_nodes = []
        for n in hou.node('/').allSubChildren():
            try:
                if n.errors():
                    error_nodes.append(n.path())
            except Exception:
                continue
        return True, (f"发现 {len(error_nodes)} 个错误节点" if error_nodes else "无错误节点"), error_nodes


def layout_children(parent_path: str) -> Tuple[bool, str]:
    """自动布局子节点"""
    if hou is None:
        return False, "Houdini 环境不可用"
    parent = hou.node(parent_path)
    if not parent:
        return False, f"节点 '{parent_path}' 不存在"
    try:
        parent.layoutChildren()
        return True, f"已自动布局 {parent_path} 的子节点"
    except Exception as e:
        return False, f"布局失败: {e}"


# ============================================================
# 节点布局工具
# ============================================================

def _layout_parent(parent_path):
    parent = hou.node(parent_path) if parent_path else None
    if parent is None:
        try:
            editor = hou.ui.curDesktop().paneTabOfType(hou.paneTabType.NetworkEditor)
            if editor:
                parent = editor.pwd()
        except Exception:
            pass
    return parent


def _layout_nodes_or_error(parent, node_paths):
    if node_paths:
        nodes = [node for node in map(hou.node, node_paths) if node]
        return nodes, "" if nodes else "指定的节点路径均无效"
    if parent is None:
        return [], "未找到目标网络"
    nodes = list(parent.children())
    return nodes, "" if nodes else f"{parent.path()} 下没有子节点"


def _read_positions(nodes, include_type=False):
    positions = []
    for node in nodes:
        pos = node.position()
        item = {
            "name": node.name(), "path": node.path(),
            "x": round(pos[0], 3), "y": round(pos[1], 3),
        }
        if include_type:
            item["type"] = node.type().name()
        positions.append(item)
    return positions


def layout_nodes(
    parent_path: str = "",
    node_paths: Optional[List[str]] = None,
    method: str = "auto",
    spacing: float = 1.0,
    anchor_position: Optional[Tuple[float, float]] = None,
) -> Tuple[bool, str, List[Dict[str, Any]]]:
    """多策略节点布局

    Args:
        parent_path: 父网络路径，留空使用当前活跃网络
        node_paths: 要布局的节点路径列表；为空时布局整个网络
        method: 布局方法 auto / tidy / native / columns
        spacing: 间距倍率（默认 1.0）
        anchor_position: 可选整体布局中心；未传时保留原始位置中心

    Returns:
        (success, message, positions_list)
        positions_list 中每项: {name, path, x, y}
    """
    if hou is None:
        return False, "Houdini 环境不可用", []

    parent = _layout_parent(parent_path)
    if parent is None:
        try:
            parent = hou.node("/obj")
        except Exception:
            pass
    if parent is None:
        return False, "未找到目标网络", []

    try:
        nodes, error = _layout_nodes_or_error(parent, node_paths)
        if error:
            return False, error, []

        # ---------- 执行布局 ----------
        layout_method_used = method

        if method == "auto":
            if node_paths:
                _layout_columns(nodes, spacing, anchor_position=anchor_position)
                layout_method_used = "tidy(auto)"
            else:
                # 全网络 → layoutChildren（支持间距）
                h_sp = 2.0 * spacing
                v_sp = 1.0 * spacing
                try:
                    parent.layoutChildren(
                        horizontal_spacing=h_sp,
                        vertical_spacing=v_sp,
                    )
                    layout_method_used = "layoutChildren"
                except TypeError:
                    # 旧版 Houdini 可能不支持间距参数
                    parent.layoutChildren()
                    layout_method_used = "layoutChildren(no-spacing)"

        elif method == "native":
            # 使用 Houdini 原生布局（借鉴 moveToGoodPosition 思路）
            # 对指定节点子集调用 layoutChildren(items=...) 或逐个 moveToGoodPosition
            try:
                parent.layoutChildren(
                    items=nodes,
                    horizontal_spacing=3.0 * spacing,
                    vertical_spacing=1.5 * spacing,
                )
                layout_method_used = "native(layoutChildren-items)"
            except TypeError:
                # 旧版 Houdini：逐个 moveToGoodPosition（保留上游节点为锚点）
                for n in nodes:
                    try:
                        n.moveToGoodPosition()
                    except Exception:
                        pass
                layout_method_used = "native(moveToGoodPosition)"

        elif method in ("tidy", "columns"):
            _layout_columns(nodes, spacing, anchor_position=anchor_position)
            layout_method_used = "tidy" if method == "tidy" else "columns(tidy)"

        else:
            return False, f"未知布局方法: {method}", []

        positions = _read_positions(nodes)
        return (
            True,
            f"已布局 {len(nodes)} 个节点（方法: {layout_method_used}）",
            positions,
        )

    except Exception as e:
        return False, f"布局失败: {e}", []


def snapshot_node_layout(nodes: list) -> Tuple[
    List[str], List[Tuple[str, str, int]], Dict[str, Tuple[float, float]],
]:
    """Read the graph data needed by the pure layout planner."""
    node_ids = [node.path() for node in nodes]
    node_set = set(node_ids)
    edges = []
    original_positions = {}
    for node_id, node in zip(node_ids, nodes):
        try:
            pos = node.position()
            original_positions[node_id] = (float(pos[0]), float(pos[1]))
        except Exception:
            original_positions[node_id] = (0.0, 0.0)
        try:
            for input_index, input_node in enumerate(node.inputs() or []):
                source = input_node.path() if input_node is not None else None
                if source in node_set:
                    edges.append((source, node_id, input_index))
        except Exception:
            continue
    return node_ids, edges, original_positions


def snapshot_layout_context(nodes: list) -> Tuple[
    List[Dict[str, Any]], List[Tuple[str, str]],
]:
    """Read the unselected sibling nodes and the wires between them and the selection."""
    selected = {node.path() for node in nodes}
    obstacles = []
    for sibling in nodes[0].parent().children():
        path = sibling.path()
        if path not in selected:
            pos = sibling.position()
            obstacles.append({
                "id": path, "x": float(pos[0]), "y": float(pos[1]),
                "width": _estimated_width(path),
            })
    external_edges = []
    for node in nodes:
        for input_node in node.inputs() or []:
            if input_node is not None and input_node.path() not in selected:
                external_edges.append((input_node.path(), node.path()))
        for output_node in node.outputs() or []:
            if output_node.path() not in selected:
                external_edges.append((node.path(), output_node.path()))
    return obstacles, external_edges


def _layout_columns(
    nodes: list,
    spacing: float = 1.0,
    anchor_position: Optional[Tuple[float, float]] = None,
) -> None:
    """按拓扑关系整理节点：主链垂直，分支左右展开。"""
    if not nodes:
        return
    node_ids, edges, original_positions = snapshot_node_layout(nodes)
    obstacles, external_edges = snapshot_layout_context(nodes)
    plan = plan_node_layout(
        node_ids, edges, original_positions, method="tidy", spacing=spacing,
        anchor_position=anchor_position,
        obstacles=obstacles, external_edges=external_edges,
    )
    for node in nodes:
        x, y = plan["positions"].get(node.path(), (0.0, 0.0))
        node.setPosition(hou.Vector2(x, y))


_TIDY_H_SPACING = 5.5
_TIDY_V_SPACING = 2.0


def _estimated_width(node_id: str) -> float:
    return max(3.2, len(node_id.rsplit('/', 1)[-1]) * 0.12 + 2.4)


def _fit_groups_into_network(
    positions: Dict[str, Tuple[float, float]],
    edges: List[Tuple[str, str, int]],
    external_edges: List[Tuple[str, str]],
    obstacles: List[Dict[str, Any]],
    spacing: float,
) -> Dict[str, Tuple[float, float]]:
    """Move each connected group next to the existing nodes it is wired to, clear of the rest."""
    scale = max(float(spacing or 1.0), 0.2)
    column = _TIDY_H_SPACING * scale
    # 1.5 keeps a group placed under its upstream outside the 1.4 vertical overlap band
    v_gap = max(_TIDY_V_SPACING * scale, 1.5)

    fixed = []
    outside = {}
    for item in obstacles:
        x, y = float(item.get("x", 0.0)), float(item.get("y", 0.0))
        outside[item.get("id")] = (x, y)
        fixed.append((x, y, float(item.get("width", 3.2)), float(item.get("height", 1.2))))

    upstream: Dict[str, List[Tuple[float, float]]] = {}
    downstream: Dict[str, List[Tuple[float, float]]] = {}
    for src, dst in external_edges:
        if src in outside and dst in positions:
            upstream.setdefault(dst, []).append(outside[src])
        elif dst in outside and src in positions:
            downstream.setdefault(src, []).append(outside[dst])

    linked: Dict[str, set] = {node_id: set() for node_id in positions}
    for src, dst, _ in edges:
        if src in linked and dst in linked:
            linked[src].add(dst)
            linked[dst].add(src)

    # Groups wired to existing nodes are placed one by one; the rest keep their tidy arrangement.
    groups: List[List[str]] = []
    loose: List[str] = []
    seen: set = set()
    for node_id in positions:
        if node_id in seen:
            continue
        group, stack = [], [node_id]
        seen.add(node_id)
        while stack:
            current = stack.pop()
            group.append(current)
            fresh = sorted(linked[current] - seen)
            seen.update(fresh)
            stack.extend(fresh)
        if any(member in upstream or member in downstream for member in group):
            groups.append(group)
        else:
            loose.extend(group)
    if loose:
        groups.append(loose)

    result = dict(positions)
    for group in groups:
        ups = [(spot, positions[m]) for m in group for spot in upstream.get(m, ())]
        downs = [(spot, positions[m]) for m in group for spot in downstream.get(m, ())]
        dx = dy = 0.0
        if ups or downs:
            links = ups + downs
            dx = sum(spot[0] - own[0] for spot, own in links) / float(len(links))
            dy = (
                min(spot[1] - own[1] for spot, own in ups) - v_gap if ups
                else max(spot[1] - own[1] for spot, own in downs) + v_gap
            )

        # Sideways offsets that would put a group node on top of a fixed one.
        blocked = []
        for member in group:
            x, y = positions[member][0] + dx, positions[member][1] + dy
            width = _estimated_width(member)
            for fixed_x, fixed_y, fixed_width, fixed_height in fixed:
                if abs(y - fixed_y) < (1.2 + fixed_height) / 2.0 + 0.2:
                    reach = max(column, (width + fixed_width) / 2.0 + 0.35)
                    blocked.append((fixed_x - x - reach, fixed_x - x + reach))
        merged: List[List[float]] = []
        for start, end in sorted(blocked):
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        offset = next(
            (end if end <= -start else start for start, end in merged if start < 0.0 < end),
            0.0,
        )

        for member in group:
            x, y = positions[member][0] + dx + offset, positions[member][1] + dy
            result[member] = (x, y)
            fixed.append((x, y, _estimated_width(member), 1.2))
    return result


class _RectIndex:
    """A center grid. One cell spans the largest possible collision distance."""

    def __init__(self, width, height):
        self.width = width
        self.height = height
        self.cells = {}

    def cell(self, x, y):
        return (int(x / self.width) if isfinite(x) else 0,
                int(y / self.height) if isfinite(y) else 0)

    def add(self, rect):
        self.cells.setdefault(self.cell(rect[1], rect[2]), []).append(rect)

    def collisions(self, x, y, width, height, pad_x=0.0, pad_y=0.0):
        col, row = self.cell(x, y)
        for i in (col - 1, col, col + 1):
            for j in (row - 1, row, row + 1):
                for rect in self.cells.get((i, j), ()):
                    if (abs(x - rect[1]) < (width + rect[3]) / 2.0 + pad_x
                            and abs(y - rect[2]) < (height + rect[4]) / 2.0 + pad_y):
                        yield rect


def overlapping_pairs(rectangles, height):
    """Yield (earlier, later) indices for (x, y, width) rectangles."""
    # Separated rows cannot overlap, irrespective of label width.
    rows = sorted(y for _, y, _ in rectangles)
    if all(b - a >= height for a, b in zip(rows, rows[1:])):
        return
    # If even the narrowest pair spans the entire center range, there
    # is no spatial pruning to do. Emit in the caller's original order.
    if rows[-1] - rows[0] < height and all(isfinite(y) for y in rows):
        xs = [r[0] for r in rectangles]
        if all(isfinite(x) for x in xs) and max(xs) - min(xs) < min(r[2] for r in rectangles):
            yield from combinations(range(len(rectangles)), 2)
            return
    index = _RectIndex(max(r[2] for r in rectangles), height)
    for i, (x, y, width) in enumerate(rectangles):
        for other in index.collisions(x, y, width, height):
            yield other[0], i
        index.add((i, x, y, width, height))


def _crossing_count(lines):
    """Sweep the longer axis, applying the original strict crossing test to candidates."""
    # A segment of zero length cannot satisfy either strict orientation test.
    lines = [line for line in lines if line[2] != line[3]]
    if len(lines) < 2:
        return 0

    def span(axis):
        coords = [p[axis] for line in lines for p in line[2:]]
        return max(coords) - min(coords)

    def orientation(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    axis = int(span(1) >= span(0))
    intervals = [(min(a[axis], b[axis]), max(a[axis], b[axis]), i)
                 for i, (_, _, a, b) in enumerate(lines)]
    active = []
    count = 0
    for start, end, i in sorted(intervals):
        src, dst, a, b = lines[i]
        active = [(right, j) for right, j in active if right >= start]
        for _, j in active:
            other_src, other_dst, c, d = lines[j]
            if src in (other_src, other_dst) or dst in (other_src, other_dst):
                continue
            if (orientation(a, b, c) * orientation(a, b, d) < 0
                    and orientation(c, d, a) * orientation(c, d, b) < 0):
                count += 1
        active.append((end, i))
    return count


def plan_node_layout(
    node_ids: List[str],
    edges: List[Tuple[str, str, int]],
    original_positions: Dict[str, Tuple[float, float]],
    method: str = "tidy",
    spacing: float = 1.0,
    anchor_position: Optional[Tuple[float, float]] = None,
    pinned_node_ids: Optional[set] = None,
    obstacles: Optional[List[Dict[str, Any]]] = None,
    external_edges: Optional[List[Tuple[str, str]]] = None,
) -> Dict[str, Any]:
    """Compute one reusable layout plan without calling Houdini APIs."""
    normalized_method = "tidy" if method in ("auto", "columns") else method
    if normalized_method == "tidy":
        positions = _compute_tidy_layout(
            node_ids,
            edges,
            spacing=spacing,
            original_positions=original_positions,
            anchor_position=anchor_position,
        )
    else:
        raise ValueError(f"布局方法不支持纯计算预览: {method}")

    if obstacles:
        positions = _fit_groups_into_network(
            positions, edges, external_edges or [], obstacles, spacing,
        )

    pinned = set(pinned_node_ids or ()) & set(node_ids)
    for node_id in pinned:
        positions[node_id] = original_positions.get(node_id, positions[node_id])

    widths = {node_id: _estimated_width(node_id) for node_id in node_ids}
    fixed = [(i, float(item.get("x", 0.0)), float(item.get("y", 0.0)),
              float(item.get("width", 3.2)), float(item.get("height", 1.2)), item.get("id"))
             for i, item in enumerate(obstacles or ())]
    max_width = max([3.2, *widths.values()] + [r[3] for r in fixed])
    max_height = max([1.2] + [r[4] for r in fixed])
    index = _RectIndex(max_width + 0.3, max_height + 0.2)
    for rect in fixed:
        index.add(rect)

    def place(node_id, ordinal, move):
        x, y = positions[node_id]
        width = widths[node_id]
        if move:
            for _ in range(ordinal + len(node_ids) + 1):
                # Honor the original obstacle/pin/insertion order across grid cells.
                collision = min((r for r in index.collisions(x, y, width, 1.2, 0.3, 0.2)
                                 if r[5] != node_id), default=None)
                if collision is None:
                    break
                x = collision[1] + (collision[3] + width) / 2.0 + 0.5
            positions[node_id] = (x, y)
        index.add((ordinal, x, y, width, 1.2, node_id))

    for ordinal, node_id in enumerate(pinned, len(fixed)):
        place(node_id, ordinal, False)
    moving = (n for n in node_ids if n not in pinned)
    for ordinal, node_id in enumerate(moving, len(fixed) + len(pinned)):
        place(node_id, ordinal, True)

    def quality_metrics(layout_positions: Dict[str, Tuple[float, float]]) -> Dict[str, Any]:
        node_rects = [(*layout_positions[n], widths[n]) for n in node_ids]
        overlap_count = sum(1 for _ in overlapping_pairs(node_rects, 1.2))

        edge_lines = [
            (source, target, layout_positions[source], layout_positions[target])
            for source, target, _ in edges
            if source in layout_positions and target in layout_positions
        ]

        crossing_count = _crossing_count(edge_lines)
        total_wire_length = sum(
            ((end[0] - start[0]) ** 2 + (end[1] - start[1]) ** 2) ** 0.5
            for _, _, start, end in edge_lines
        )
        movements = [
            (
                (layout_positions[node_id][0] - original_positions[node_id][0]) ** 2
                + (layout_positions[node_id][1] - original_positions[node_id][1]) ** 2
            ) ** 0.5
            for node_id in node_ids
            if node_id in original_positions
        ]
        return {
            "overlap_count": overlap_count,
            "crossing_count": crossing_count,
            "total_wire_length": round(total_wire_length, 6),
            "total_movement": round(sum(movements), 6),
            "max_movement": round(max(movements, default=0.0), 6),
        }

    return {
        "method": normalized_method,
        "positions": positions,
        "metrics_before": quality_metrics(original_positions),
        "metrics_after": quality_metrics(positions),
    }


def _compute_tidy_layout(
    node_ids: List[str],
    edges: List[Tuple[str, str, int]],
    spacing: float = 1.0,
    original_positions: Optional[Dict[str, Tuple[float, float]]] = None,
    anchor_position: Optional[Tuple[float, float]] = None,
) -> Dict[str, Tuple[float, float]]:
    """Compute readable DAG positions without depending on Houdini APIs.

    Upstream nodes are placed above downstream nodes. Multi-input parents are
    nudged left/right according to input index, so V-shaped joins are easier to
    read than Houdini's generic auto-layout for generated networks.
    """
    if not node_ids:
        return {}

    spacing = max(float(spacing or 1.0), 0.2)
    # h_sp: Houdini 节点宽度约 70px (~3.2 hou units)，标签最多 ~20 chars (~2.4 hou units)。
    # 5.5 units 保证最短标签不重叠；长标签通过后续 collision pass 继续推开。
    h_sp = _TIDY_H_SPACING * spacing
    v_sp = _TIDY_V_SPACING * spacing
    order = {node_id: idx for idx, node_id in enumerate(node_ids)}
    node_set = set(node_ids)
    filtered_edges = [
        (src, dst, int(input_index or 0))
        for src, dst, input_index in edges
        if src in node_set and dst in node_set and src != dst
    ]

    parents: Dict[str, List[Tuple[str, int]]] = {node_id: [] for node_id in node_ids}
    children: Dict[str, List[Tuple[str, int]]] = {node_id: [] for node_id in node_ids}
    in_degree: Dict[str, int] = {node_id: 0 for node_id in node_ids}
    for src, dst, input_index in filtered_edges:
        parents[dst].append((src, input_index))
        children[src].append((dst, input_index))
        in_degree[dst] += 1

    from collections import deque
    depth: Dict[str, int] = {}
    queue = deque(sorted(
        (node_id for node_id in node_ids if in_degree[node_id] == 0),
        key=lambda node_id: order[node_id],
    ))
    for node_id in queue:
        depth[node_id] = 0

    remaining_degree = dict(in_degree)
    while queue:
        current = queue.popleft()
        current_depth = depth.get(current, 0)
        for child_id, _ in children[current]:
            depth[child_id] = max(depth.get(child_id, 0), current_depth + 1)
            remaining_degree[child_id] -= 1
            if remaining_degree[child_id] == 0:
                queue.append(child_id)

    for node_id in node_ids:
        if node_id not in depth:
            upstream_depths = [depth[p] for p, _ in parents[node_id] if p in depth]
            depth[node_id] = (max(upstream_depths) + 1) if upstream_depths else 0

    connected = {src for src, _, _ in filtered_edges} | {dst for _, dst, _ in filtered_edges}
    layers: Dict[int, List[str]] = {}
    isolated: List[str] = []
    for node_id in node_ids:
        if node_id not in connected:
            isolated.append(node_id)
        else:
            layers.setdefault(depth.get(node_id, 0), []).append(node_id)

    def original_x(node_id: str) -> float:
        if original_positions and node_id in original_positions:
            return original_positions[node_id][0]
        return float(order[node_id])

    for layer_nodes in layers.values():
        layer_nodes.sort(key=lambda node_id: (original_x(node_id), order[node_id]))
    isolated.sort(key=lambda node_id: (original_x(node_id), order[node_id]))

    x_pos: Dict[str, float] = {}
    for layer_index in sorted(layers):
        layer_nodes = layers[layer_index]
        for idx, node_id in enumerate(layer_nodes):
            x_pos[node_id] = (idx - (len(layer_nodes) - 1) / 2.0) * h_sp

    input_counts = {child: max((i for _, i in links), default=0) + 1
                    for child, links in parents.items()}

    def pack_by_targets(items: List[Tuple[str, float]]) -> None:
        if not items:
            return
        if len(items) == 1:
            node_id, target = items[0]
            x_pos[node_id] = target + 0.0
            return
        items = sorted(items, key=lambda item: (item[1], order[item[0]]))
        packed: List[Tuple[str, float, float]] = []
        right_edge = None
        for node_id, target in items:
            x_value = target if right_edge is None else max(target, right_edge + h_sp)
            packed.append((node_id, target, x_value))
            right_edge = x_value
        shift = sum(target - x_value for _, target, x_value in packed) / float(len(packed))
        for node_id, _, x_value in packed:
            x_pos[node_id] = x_value + shift

    sorted_layers = sorted(layers)
    for _ in range(3):
        previous = x_pos.copy()
        for layer_index in sorted_layers:
            targets = []
            for node_id in layers[layer_index]:
                if not parents[node_id]:
                    targets.append((node_id, x_pos.get(node_id, 0.0)))
                    continue
                parent_targets = [x_pos.get(parent_id, 0.0) for parent_id, _ in parents[node_id]]
                targets.append((node_id, sum(parent_targets) / float(len(parent_targets))))
            pack_by_targets(targets)

        for layer_index in reversed(sorted_layers):
            targets = []
            for node_id in layers[layer_index]:
                if not children[node_id]:
                    targets.append((node_id, x_pos.get(node_id, 0.0)))
                    continue
                child_targets = []
                for child_id, input_index in children[node_id]:
                    count = max(input_counts[child_id], 1)
                    offset = (input_index - (count - 1) / 2.0) * min(h_sp * 0.9, h_sp)
                    child_targets.append(x_pos.get(child_id, 0.0) + offset)
                targets.append((node_id, sum(child_targets) / float(len(child_targets))))
            pack_by_targets(targets)
        if x_pos == previous:
            break

    positions: Dict[str, Tuple[float, float]] = {}
    for node_id in node_ids:
        if node_id in connected:
            positions[node_id] = (x_pos.get(node_id, 0.0), -depth.get(node_id, 0) * v_sp)

    if isolated:
        main_max_x = max([pos[0] for pos in positions.values()] or [0.0])
        iso_x = main_max_x + h_sp * 1.6
        for idx, node_id in enumerate(isolated):
            positions[node_id] = (iso_x, -idx * v_sp)

    if anchor_position is not None or original_positions:
        if anchor_position is not None:
            anchor_x = float(anchor_position[0])
            anchor_y = float(anchor_position[1])
        else:
            selected_positions = [original_positions.get(node_id, (0.0, 0.0)) for node_id in node_ids]
            anchor_x = sum(pos[0] for pos in selected_positions) / float(len(selected_positions))
            anchor_y = sum(pos[1] for pos in selected_positions) / float(len(selected_positions))
        new_positions = [positions[node_id] for node_id in node_ids]
        center_x = sum(pos[0] for pos in new_positions) / float(len(new_positions))
        center_y = sum(pos[1] for pos in new_positions) / float(len(new_positions))
        positions = {
            node_id: (x - center_x + anchor_x, y - center_y + anchor_y)
            for node_id, (x, y) in positions.items()
        }

    return positions


def get_node_positions(
    parent_path: str = "",
    node_paths: Optional[List[str]] = None,
) -> Tuple[bool, str, List[Dict[str, Any]]]:
    """获取节点位置信息

    Args:
        parent_path: 父网络路径（当 node_paths 为空时使用）
        node_paths: 特定节点路径列表

    Returns:
        (success, message, positions_list)
        positions_list 每项: {name, path, x, y, type}
    """
    if hou is None:
        return False, "Houdini 环境不可用", []

    parent = None if node_paths else _layout_parent(parent_path)
    nodes, error = _layout_nodes_or_error(parent, node_paths)
    if error:
        return False, error, []
    positions = _read_positions(nodes, include_type=True)
    return True, f"获取了 {len(positions)} 个节点的位置", positions


# ============================================================
# NetworkBox 操作
# ============================================================

# NetworkBox 语义颜色预设
_BOX_COLORS: Dict[str, Tuple[float, float, float]] = {
    "input":      (0.2, 0.4, 0.8),   # 蓝色 - 数据输入
    "processing": (0.3, 0.7, 0.3),   # 绿色 - 几何处理
    "deform":     (0.8, 0.6, 0.2),   # 橙色 - 变形/动画
    "output":     (0.7, 0.2, 0.3),   # 红色 - 输出/渲染
    "simulation": (0.6, 0.3, 0.7),   # 紫色 - 物理模拟
    "utility":    (0.5, 0.5, 0.5),   # 灰色 - 辅助工具
}


def create_network_box(
    parent_path: str,
    name: str = "",
    comment: str = "",
    color_preset: str = "",
    node_paths: Optional[List[str]] = None
) -> Tuple[bool, str, Optional[Any]]:
    """创建 NetworkBox 并可选地将节点加入其中

    Args:
        parent_path: 父网络路径（如 /obj/geo1）
        name: box 名称
        comment: 注释（显示在标题栏，描述这组节点的功能）
        color_preset: 颜色预设（input/processing/deform/output/simulation/utility）
        node_paths: 要加入 box 的节点路径列表

    Returns:
        (success, message, network_box_or_None)
    """
    if hou is None:
        return False, "Houdini 环境不可用", None

    parent = hou.node(parent_path)
    if not parent:
        return False, f"父网络 '{parent_path}' 不存在", None

    try:
        box = parent.createNetworkBox(name or None)

        if comment:
            box.setComment(comment)

        # 设置颜色
        if color_preset and color_preset in _BOX_COLORS:
            r, g, b = _BOX_COLORS[color_preset]
            box.setColor(hou.Color((r, g, b)))

        # 添加节点
        added = []
        if node_paths:
            for np in node_paths:
                node = hou.node(np)
                if node:
                    box.addNode(node)
                    added.append(np)

            if added:
                box.fitAroundContents()

        msg = f"已创建 NetworkBox: {box.name()}"
        if comment:
            msg += f" ({comment})"
        if added:
            msg += f"，包含 {len(added)} 个节点"

        return True, msg, box
    except Exception as e:
        return False, f"创建 NetworkBox 失败: {e}", None


def add_nodes_to_box(
    parent_path: str,
    box_name: str,
    node_paths: List[str],
    auto_fit: bool = True
) -> Tuple[bool, str]:
    """将节点添加到已有的 NetworkBox

    Args:
        parent_path: 父网络路径
        box_name: 目标 NetworkBox 名称
        node_paths: 要添加的节点路径列表
        auto_fit: 是否自动调整 box 大小

    Returns:
        (success, message)
    """
    if hou is None:
        return False, "Houdini 环境不可用"

    parent = hou.node(parent_path)
    if not parent:
        return False, f"父网络 '{parent_path}' 不存在"

    # 查找 NetworkBox
    target_box = None
    for box in parent.networkBoxes():
        if box.name() == box_name:
            target_box = box
            break

    if not target_box:
        return False, f"未找到 NetworkBox: {box_name}"

    added = []
    for np in node_paths:
        node = hou.node(np)
        if node:
            target_box.addNode(node)
            added.append(np)

    if auto_fit and added:
        target_box.fitAroundContents()

    return True, f"已将 {len(added)} 个节点添加到 {box_name}"


def set_network_box_comment(
    parent_path: str,
    box_name: str,
    comment: str,
) -> Tuple[bool, str, Optional[Dict[str, str]]]:
    """原地修改已有 NetworkBox 的注释，并回读确认结果。"""
    if hou is None:
        return False, "Houdini 环境不可用", None
    parent = hou.node(parent_path)
    if not parent:
        return False, f"父网络 '{parent_path}' 不存在", None

    matches = [box for box in parent.networkBoxes() if box.name() == box_name]
    if not matches:
        return False, f"未找到 NetworkBox: {box_name}", None
    if len(matches) != 1:
        return False, f"NetworkBox 名称不唯一: {box_name}", None

    box = matches[0]
    try:
        old_comment = box.comment() or ""
        box.setComment(comment)
        actual_comment = box.comment() or ""
    except Exception as exc:
        return False, f"修改 NetworkBox 注释失败: {exc}", None
    if actual_comment != comment:
        return False, f"NetworkBox 注释回读不一致: {box_name}", {
            "box_name": box_name,
            "old_comment": old_comment,
            "new_comment": actual_comment,
        }
    return True, f"已更新 NetworkBox '{box_name}' 的注释", {
        "box_name": box_name,
        "old_comment": old_comment,
        "new_comment": actual_comment,
    }


def list_network_boxes(parent_path: str) -> Tuple[bool, str, List[Dict[str, Any]]]:
    """列出网络中所有 NetworkBox 及其内容

    Args:
        parent_path: 父网络路径

    Returns:
        (success, message, boxes_info_list)
    """
    if hou is None:
        return False, "Houdini 环境不可用", []

    parent = hou.node(parent_path)
    if not parent:
        return False, f"父网络 '{parent_path}' 不存在", []

    boxes_info = []
    for box in parent.networkBoxes():
        nodes = box.nodes()
        boxes_info.append({
            "name": box.name(),
            "comment": box.comment() or "",
            "node_count": len(nodes),
            "nodes": [n.path() for n in nodes],
            "minimized": box.isMinimized(),
        })

    return True, f"找到 {len(boxes_info)} 个 NetworkBox", boxes_info