# -*- coding: utf-8 -*-
"""Tool result rendering, VEX previews, node operation cards, and shell widgets."""

import json
import re
from houdini_agent.core.streaming_parser import response_for_output

from houdini_agent.qt_compat import QtCore, invoke_on_main, is_qobject_alive, on_ui_thread
from houdini_agent.ui.cursor_chat_widgets import (
    NodeOperationLabel,
    StreamingCodePreview,
)
from houdini_agent.ui.cursor_rich_content import (
    PythonShellWidget,
    SystemShellWidget,
)
from houdini_agent.ui.i18n import tr
from houdini_agent.utils.undo_guard import deletion_guard, input_source, restore_parameter, undo_created


class ToolResultMixin:
    def _add_tool_result(self, name: str, result: dict, arguments: dict = None):
        """添加工具结果到执行流程（自动压缩长结果）"""
        if getattr(self, '_discard_run_output', False) is True:
            return
        run_id = getattr(getattr(self, "_harness_state", None), "run_id", "")

        def display(text):
            invoke_on_main(self, "_add_tool_result_ui", name, text, run_id)

        success = result.get('success', True)
        result_text = str(result.get('result', '') if success else result.get('error') or result.get('result', ''))
        if name in ('run_skill', 'get_skill_instructions') and isinstance(arguments, dict):
            resp = response_for_output(self)
            if resp is not None and hasattr(resp, '_feedback_calls'):
                params = arguments.get('params') or {}
                resp._feedback_calls.append({'tool': name, 'skill': arguments.get('skill_name'),
                                             'success': result.get('success'),
                                             'flags': {key: value for key, value in params.items()
                                                       if type(value) is bool} if isinstance(params, dict) else {}})
        
        # ★ 从工具结果和参数中提取节点路径，用于后处理裸节点名
        self._collect_node_paths_from_tool(result, arguments)
        
        # 压缩工具结果以节省 token（如果结果很长）
        if self._auto_optimize and len(result_text) > 300:
            compressed_summary = self.token_optimizer.compress_tool_result(result, max_length=200)
            # 在历史中使用压缩版本，但 UI 中显示完整版本
            # 注意：这里只影响显示，实际保存到历史时会使用压缩版本
        
        # === execute_python 专用展示 ===
        if name == 'execute_python' and arguments:
            code = arguments.get('code', '')
            if code:
                shell_data = {
                    'code': code,
                    'output': result.get('result', ''),
                    'error': result.get('error', ''),
                    'success': success,
                }
                self._addPythonShell.emit(code, json.dumps(shell_data))
                # 同时设置 ToolCallItem 结果
                short = f"[ok] Python ({len(code.splitlines())} lines)" if success else f"[err] {result_text[:50]}"
                display(short)
                # ★ 如果 execute_python 导致了节点变更，额外生成 checkpoint
                if result.get('_node_changes'):
                    self._emit_node_operation(name, result)
                return
        
        # === execute_shell 专用展示 ===
        if name == 'execute_shell' and arguments:
            command = arguments.get('command', '')
            if command:
                shell_data = {
                    'command': command,
                    'output': result.get('result', ''),
                    'error': result.get('error', ''),
                    'success': success,
                    'cwd': arguments.get('cwd', ''),
                }
                self._addSystemShell.emit(command, json.dumps(shell_data))
                short = f"[ok] $ {command[:40]}" if success else f"[err] {result_text[:50]}"
                display(short)
                return
        
        # Route each batch edit through the normal per-parameter card/ownership checks.
        if name == 'batch_set_parameters':
            for snap in (result.get('_undo_snapshot') or {}).get('parameters', []):
                self._emit_node_operation('set_node_parameter', {'_undo_snapshot': snap})
        if name == 'create_nodes_batch' and not success and result.get('partial') and result.get('_undo_snapshot'):
            self._emit_node_operation(name, result)

        # ★ 通用节点变更检测：任何工具如果通过 before/after 快照检测到节点变更，生成 checkpoint
        if (name not in ('create_node', 'create_nodes_batch', 'create_wrangle_node', 'delete_node', 'set_node_parameter')
                and result.get('_node_changes') and result.get('success')):
            self._emit_node_operation(name, result)
        
        # 检查是否是节点操作，需要高亮显示
        # 但如果是失败的操作，也要显示错误信息
        if name in ('create_node', 'create_nodes_batch', 'create_wrangle_node', 'delete_node', 'set_node_parameter'):
            if result.get('success'):
                # 成功时使用节点操作标签（通过线程安全队列传递 dict，避免 PySide6 Signal(object) 崩溃）
                if name != 'create_nodes_batch' or (result.get('dry_run') is False and result.get('_undo_snapshot')):
                    self._emit_node_operation(name, result)
                # 同时设置 ToolCallItem 结果（折叠式，可展开查看完整内容）
                display(f"[ok] {result_text}")
                return
        
        # 添加到执行流程（CollapsibleSection 风格，点击展开查看完整结果）
        if response_for_output(self):
            prefix = "[partial]" if result.get("partial") else ("[ok]" if success else "[err]")
            if not success:
                self._addStatus.emit(
                    f"恢复建议: {name} 执行失败，可点 Policy 按钮查看时间线并切换 Plan/Ask。"
                )
            display(f"{prefix} {result_text}")
    
    @QtCore.Slot(str, str, str)
    def _add_tool_result_ui(self, name: str, result: str, run_id=""):
        """One queued channel for execution headers and their prefixed results."""
        if not on_ui_thread(self) or getattr(self, "_ai_tab_active", True) is False:
            return
        if run_id:
            run = getattr(self, "_harness_state", None)
            if (run_id != getattr(run, "run_id", None) or run.session_id != self._agent_session_id
                    or self._agent_response is None):
                return
        try:
            resp = response_for_output(self)
            if not is_qobject_alive(resp):
                return
            if not result:
                self._on_add_status(f"[tool]{name}")
                return
            if name in self._VEX_TOOLS and result.startswith("[err]"):
                self._finalize_streaming_preview()
            resp.add_tool_result(name, result)
        except RuntimeError:
            pass  # widget 已被 clear 销毁

    @QtCore.Slot(str, str)
    def _add_collapsible_result(self, name: str, result: str):
        resp = response_for_output(self)
        if resp:
            resp.add_collapsible(f"Result: {name}", result)

    @staticmethod
    def _extract_node_paths(text: str, tool_name: str = '') -> list:
        """从工具返回的结果文本中提取 **实际操作** 的节点路径
        
        只提取真正被创建/删除的节点路径，忽略上下文信息
        （父网络、输入/输出连接等附属路径）。
        
        各工具的返回格式:
        - create_node:      "✓/obj/geo1/scatter1 (父网络: /obj/geo1, ...)"
        - create_nodes_batch:"已创建 3 个节点: /obj/geo1/a, /obj/geo1/b, /obj/geo1/c"
        - create_wrangle_node:"已创建 Wrangle 节点: /obj/geo1/attribwrangle1"
        - delete_node:      "已删除节点: /obj/geo1/scatter1 (父网络: ...)"
        """
        import re
        _PATH_RE = r'(/(?:obj|out|ch|shop|stage|mat|tasks)[/\w]*)'
        
        if tool_name == 'create_node':
            # 格式: "✓/obj/geo1/scatter1 (父网络: /obj/geo1, ...)"
            # 只取 ✓ 后面的第一个路径
            m = re.match(r'[✓\s]*' + _PATH_RE, text)
            return [m.group(1)] if m else []
        
        if tool_name == 'delete_node':
            # 格式: "已删除节点: /obj/geo1/scatter1 (父网络: ...)"
            # 只取 "已删除节点:" 后面的第一个路径
            m = re.search(r'已删除节点:\s*' + _PATH_RE, text)
            if m:
                return [m.group(1)]
            # fallback: 取文本中第一个路径
            m = re.search(_PATH_RE, text)
            return [m.group(1)] if m else []
        
        if tool_name == 'create_nodes_batch':
            return []  # 批建只接受执行器记录的节点身份，展示文本不授权撤销。
        
        if tool_name == 'create_wrangle_node':
            # 格式: "已创建 Wrangle 节点: /obj/geo1/attribwrangle1"
            m = re.search(r'节点:\s*' + _PATH_RE, text)
            return [m.group(1)] if m else []
        
        # 未知工具 → 保守策略：只取第一个路径
        m = re.search(_PATH_RE, text)
        return [m.group(1)] if m else []
    
    # ── 流式 VEX 预览 ─────────────────────────────────────
    # VEX 相关的工具名（只有这些才需要流式预览）
    _VEX_TOOLS = frozenset({'create_wrangle_node', 'set_node_parameter'})

    # 常见的 VEX/代码参数名（set_node_parameter 只有在设置这些参数时才做流式预览）
    _VEX_PARAM_NAMES = frozenset({
        'snippet', 'vex_code', 'code', 'script', 'python',
        'sopoutput', 'command', 'expr', 'expression',
    })

    @QtCore.Slot(str, str, str, str)
    def _on_tool_args_delta(self, session_id: str, tool_name: str, delta: str, accumulated: str):
        """主线程 slot：处理 tool_call 参数增量，流式预览 VEX 代码 / Plan 生成进度"""
        try:
            # ★ Plan 模式：create_plan 参数流式 → 创建/更新流式卡片
            if tool_name == 'create_plan':
                if not session_id or session_id != self._session_id or session_id != self._agent_session_id:
                    return
                # 首次收到 create_plan 参数 → 立即创建流式卡片
                if self._streaming_plan_card is None:
                    self._on_create_streaming_plan()
                self._show_plan_generation_progress(accumulated)
                self._updateStreamingPlan.emit(accumulated)
                return

            if tool_name not in self._VEX_TOOLS:
                return

            # set_node_parameter 只对 VEX/代码参数做流式预览
            if tool_name == 'set_node_parameter':
                # 尝试从已累积的 JSON 中提取 param_name
                import re as _re
                m = _re.search(r'"param_name"\s*:\s*"([^"]*)"', accumulated)
                if m:
                    param_name = m.group(1).lower()
                    if param_name not in self._VEX_PARAM_NAMES:
                        return
                # 如果 param_name 还没出现，暂不创建预览（等到能确认是 VEX 参数再说）

            # 从不完整的 JSON 中增量提取 VEX 代码
            code = self._extract_vex_from_partial_json(tool_name, accumulated)
            if not code:
                return
            
            # 对于 set_node_parameter，只有代码超过一定长度才显示预览（避免为 "1.5" 这种值创建预览）
            if tool_name == 'set_node_parameter' and len(code) < 10 and '\n' not in code:
                return

            # 如果还没有 StreamingCodePreview，则创建
            if self._streaming_preview is None or self._streaming_preview_tool != tool_name:
                resp = response_for_output(self)
                if not resp:
                    return
                self._streaming_preview = StreamingCodePreview(tool_name, parent=resp)
                self._streaming_preview_tool = tool_name
                self._streaming_last_code = ""
                resp.details_layout.addWidget(self._streaming_preview)
                self._scroll_agent_to_bottom()

            # 更新预览（StreamingCodePreview 内部做增量追加）
            self._streaming_preview.update_code(code)
            self._streaming_last_code = code
        except RuntimeError:
            pass  # widget 已被销毁

    def _extract_vex_from_partial_json(self, tool_name: str, accumulated: str) -> str:
        """从不完整的 JSON 字符串中增量提取 VEX 代码字段
        
        create_wrangle_node → 提取 "vex_code" 字段
        set_node_parameter  → 提取 "value" 字段
        """
        import re as _re
        # 确定要提取的字段名
        if tool_name == 'create_wrangle_node':
            field_pattern = r'"vex_code"\s*:\s*"'
        else:
            field_pattern = r'"value"\s*:\s*"'

        m = _re.search(field_pattern, accumulated)
        if not m:
            return ""
        start = m.end()

        # 从 start 开始，解析 JSON 字符串内容（处理转义字符）
        result_chars = []
        i = start
        while i < len(accumulated):
            ch = accumulated[i]
            if ch == '\\' and i + 1 < len(accumulated):
                next_ch = accumulated[i + 1]
                if next_ch == 'n':
                    result_chars.append('\n')
                elif next_ch == 't':
                    result_chars.append('\t')
                elif next_ch == '"':
                    result_chars.append('"')
                elif next_ch == '\\':
                    result_chars.append('\\')
                elif next_ch == '/':
                    result_chars.append('/')
                elif next_ch == 'r':
                    result_chars.append('\r')
                else:
                    result_chars.append(next_ch)
                i += 2
            elif ch == '"':
                break  # 字符串字面量结束
            else:
                result_chars.append(ch)
                i += 1
        return ''.join(result_chars)

    def _finalize_streaming_preview(self):
        """流式预览结束：移除预览 widget（ParamDiffWidget 会接替展示正式 diff）"""
        if self._streaming_preview is not None:
            try:
                self._streaming_preview.setVisible(False)
                self._streaming_preview.deleteLater()
            except RuntimeError:
                pass
            self._streaming_preview = None
            self._streaming_preview_tool = ""
            self._streaming_last_code = ""

    def _emit_node_operation(self, name: str, result: dict):
        """线程安全地将节点操作载荷入队并发射无参信号（规避 PySide6 跨线程 Signal(object/dict) 段错误）。"""
        import queue as _q
        owner = getattr(self, '_agent_session_id', None) or self._session_id
        self.__dict__.setdefault('_pending_node_op_queue', _q.Queue()).put(
            (owner, response_for_output(self), name, result))
        self._addNodeOperation.emit()

    @QtCore.Slot()
    def _on_add_node_operation(self, name=None, result=None):
        """处理节点操作高亮显示"""
        try:
            owner = getattr(self, '_agent_session_id', None) or getattr(self, '_session_id', None)
            resp = response_for_output(self)
            if name is None and result is None:
                pending_q = getattr(self, '_pending_node_op_queue', None)
                if pending_q is None:
                    return
                try:
                    owner, resp, name, result = pending_q.get_nowait()
                    if (owner not in self._sessions or getattr(self, '_discard_run_output', False)
                            or resp is None or (resp is not self._agent_response and
                            resp is not self._sessions[owner].get('current_response') and
                            not (owner == self._session_id and resp is self._current_response))):
                        return
                except Exception:
                    return
            # ★ 工具执行完毕 → 结束流式预览
            if name in self._VEX_TOOLS:
                self._finalize_streaming_preview()
            
            if not resp:
                return
            visible = owner == getattr(self, '_session_id', None)
            pending = self._pending_ops if visible else self._sessions[owner].setdefault('pending_ops', [])

            if not isinstance(result, dict):
                result = {}
            
            label = None
            result_text = str(result.get('result', ''))
            undo_snapshot = result.get('_undo_snapshot')
            
            # ---- 收集路径 & 操作类型 ----
            op_type = 'create'
            paths: list = []
            
            if name in ('create_node', 'create_wrangle_node', 'create_nodes_batch'):
                if name == 'create_nodes_batch' and (result.get('dry_run') is not False or
                        not (result.get('success') or result.get('partial'))):
                    return
                targets = undo_snapshot.get('created_nodes') if isinstance(undo_snapshot, dict) else None
                if not isinstance(targets, list) or not targets or not all(
                    isinstance(t, dict) and isinstance(t.get('path'), str)
                    and type(t.get('session_id')) is int for t in targets
                ):
                    return
                paths = [t['path'] for t in targets]
                undo_snapshot = dict(undo_snapshot, created_nodes=list(targets))
                label = NodeOperationLabel('create', len(paths), paths)

            elif name == 'delete_node':
                op_type = 'delete'
                paths = self._extract_node_paths(result_text, 'delete_node') or ([result_text] if result_text else [])
                label = NodeOperationLabel('delete', 1, paths) if paths else None
            
            elif name == 'set_node_parameter':
                op_type = 'modify'
                # undo_snapshot 包含 node_path, param_name, old_value, new_value
                # ★ 无 snapshot = 参数值未变化 → 不显示 checkpoint（避免用户困惑）
                if undo_snapshot:
                    undo_snapshot = dict(undo_snapshot)  # Local versions must not alter tool history.
                    node_path = undo_snapshot.get("node_path", "")
                    param_name = undo_snapshot.get("param_name", "")
                    old_val = undo_snapshot.get("old_value", "")
                    new_val = undo_snapshot.get("new_value", "")
                    paths = [node_path] if node_path else []
                    # 传 param_diff 给 NodeOperationLabel，展示红绿 diff
                    param_diff = {
                        "param_name": param_name,
                        "old_value": old_val,
                        "new_value": new_val,
                    }
                    label = NodeOperationLabel('modify', 1, paths, param_diff=param_diff) if paths else None
            
            # Generic tool diffs have no undo credentials. Keep their path labels read-only.
            if label is None:
                changes = result.get('_node_changes') or {}
                for kind, key in (('create', 'created'), ('delete', 'deleted')):
                    changed = [entry['path'] for entry in changes.get(key, [])]
                    if changed:
                        info = NodeOperationLabel(kind, len(changed), changed)
                        info.nodeClicked.connect(self._navigate_to_node)
                        info._undo_btn.setVisible(False)
                        info._keep_btn.setVisible(False)
                        resp.details_layout.addWidget(info)
                return

            label.nodeClicked.connect(self._navigate_to_node)
            if ((op_type == 'delete' and not (undo_snapshot or {}).get('guard'))
                    or (op_type == 'modify' and not undo_snapshot.get('new_raw'))):
                label._undo_btn.setEnabled(False)
                label._undo_btn.setToolTip(tr('toast.undo_conflict', ', '.join(paths)))
                resp.details_layout.addWidget(label)
                return
            label._undo_owner = owner
            # 用 lambda 捕获当前操作的上下文，使撤销精确到这一条操作
            label.undoRequested.connect(
                lambda _label=label, _op=op_type, _paths=list(paths), _snap=undo_snapshot:
                    self._undo_operation_card(_label, _op, _paths, _snap)
            )
            resp.details_layout.addWidget(label)

            # ★ 追踪未决操作 → Undo All / Keep All 按钮可见
            entry = (label, op_type, list(paths), undo_snapshot)
            pending.append(entry)
            label.decided.connect(self._update_batch_bar)
            if visible:
                self._update_batch_bar()

            self._scroll_agent_to_bottom()
        except RuntimeError:
            pass  # widget 已被 clear 销毁
    
    def _navigate_to_node(self, node_path: str):
        """点击节点标签时，跳转到该节点并选中"""
        try:
            import hou
            node = hou.node(node_path)
            if node is None:
                self._show_toast(tr('toast.node_not_exist', node_path))
                return
            
            # 选中节点
            node.setSelected(True, clear_all_selected=True)
            
            # 在网络编辑器中跳转到该节点
            try:
                editor = hou.ui.curDesktop().paneTabOfType(hou.paneTabType.NetworkEditor)
                if editor:
                    # 先切换到节点的父网络
                    parent = node.parent()
                    if parent:
                        editor.cd(parent.path())
                    editor.homeToSelection()
            except Exception:
                pass
            
            # 更新节点上下文栏
            self._refresh_node_context()
            
        except ImportError:
            self._show_toast(tr('toast.houdini_unavailable'))
        except Exception as e:
            self._show_toast(tr('toast.jump_failed', e))
    
    # ----------------------------------------------------------------
    # ★ 递归恢复节点树（用于 undo delete 操作）
    # ----------------------------------------------------------------
    def _restore_node_from_snapshot(self, hou, snapshot: dict, _parent_override=None):
        """从快照递归重建节点及其整棵子节点树
        
        Args:
            hou: Houdini 模块引用
            snapshot: _snapshot_node 生成的快照字典
            _parent_override: 若不为 None，则在此节点下创建（用于递归重建子节点）
        
        Returns:
            新建的 hou.Node，或 None（失败时）
        """
        if not snapshot:
            return None
        
        parent_path = snapshot.get("parent_path", "")
        node_type = snapshot.get("node_type", "")
        node_name = snapshot.get("node_name", "")
        has_children_snapshot = bool(snapshot.get("children"))
        
        parent = _parent_override or hou.node(parent_path)
        if parent is None:
            return None
        
        # 1) 创建节点
        # ★ 如果快照中有子节点数据，必须禁止自动创建默认子节点
        #   否则 geo 等容器节点会自动生成 file1 等默认子节点，
        #   与我们递归恢复的原始子节点冲突（名称冲突/多余节点）
        try:
            if has_children_snapshot:
                new_node = parent.createNode(
                    node_type, node_name,
                    run_init_scripts=False,
                    load_contents=False,
                )
            else:
                new_node = parent.createNode(node_type, node_name)
        except Exception:
            return None
        
        # 2) 恢复位置
        pos = snapshot.get("position")
        if pos and len(pos) == 2:
            try:
                new_node.setPosition(hou.Vector2(pos[0], pos[1]))
            except Exception:
                pass
        
        # 3) 恢复参数
        for parm_name, val in snapshot.get("params", {}).items():
            try:
                parm = new_node.parm(parm_name)
                if parm is None:
                    continue
                if isinstance(val, dict) and "expr" in val:
                    lang_str = val.get("lang", "Hscript")
                    lang = (hou.exprLanguage.Python
                            if "python" in lang_str.lower()
                            else hou.exprLanguage.Hscript)
                    parm.setExpression(val["expr"], lang)
                else:
                    parm.set(val)
            except Exception:
                continue
        
        # 4) ★ 清空可能残留的默认子节点（以防万一，确保干净恢复）
        if has_children_snapshot:
            try:
                for default_child in list(new_node.children()):
                    try:
                        default_child.destroy()
                    except Exception:
                        pass
            except Exception:
                pass
        
        # 5) ★ 递归重建子节点
        children_map: dict = {}  # name → hou.Node  用于稍后恢复内部连接
        for child_snap in snapshot.get("children", []):
            child_node = self._restore_node_from_snapshot(hou, child_snap, _parent_override=new_node)
            if child_node:
                children_map[child_node.name()] = child_node
        
        # 6) ★ 恢复子节点间的内部连接
        for iconn in snapshot.get("internal_connections", []):
            try:
                src_node = children_map.get(iconn["src_name"])
                dest_node = children_map.get(iconn["dest_name"])
                if src_node and dest_node:
                    dest_node.setInput(iconn["dest_input"], src_node)
            except Exception:
                continue
        
        # External ports can be edited by callbacks while the node is being created.
        if _parent_override is None:
            guard = snapshot['guard']
            for conn in snapshot['input_connections']:
                path = conn['source_path']
                src = hou.node(path)
                if src is None or src.sessionId() != guard['endpoints'][path]:
                    raise RuntimeError(tr('toast.undo_conflict', path))
                new_node.setInput(conn['input_index'], src, conn.get('output_index', 0))
            for i, conn in enumerate(snapshot['output_connections']):
                path = conn['dest_path']
                dest = hou.node(path)
                index = conn['dest_input_index']
                if (dest is None or dest.sessionId() != guard['endpoints'][path]
                        or input_source(dest, index) != guard['sources'][i]):
                    raise RuntimeError(tr('toast.undo_conflict', path))
                dest.setInput(index, new_node, conn.get('output_index', 0))

        # 9) 恢复标志位
        try:
            if snapshot.get("display_flag") and hasattr(new_node, 'setDisplayFlag'):
                new_node.setDisplayFlag(True)
            if snapshot.get("render_flag") and hasattr(new_node, 'setRenderFlag'):
                new_node.setRenderFlag(True)
        except Exception:
            pass
        
        return new_node

    def _undo_operation_card(self, label, op_type, paths, snapshot):
        if getattr(self, '_agent_session_id', None) is not None:
            self._show_toast(tr('toast.undo_busy'))
            return False
        if '_undo_owner' in label.__dict__ and label._undo_owner != getattr(self, '_session_id', None):
            return False
        if not label._decided and self._undo_node_operation(op_type, paths, snapshot):
            label.mark_undone()
            return True
        return False

    def _undo_node_operation(self, op_type: str = 'create',
                              node_paths: list = None,
                              undo_snapshot: dict = None):
        """精确撤销单次节点操作
        
        - create 操作 → 删除该节点（by path）
        - delete 操作 → 从快照递归重建该节点及所有子节点
        - modify 操作 → 恢复参数旧值
        """
        try:
            import hou
        except ImportError:
            self._show_toast(tr('toast.houdini_unavailable'))
            return
        
        def conflict():
            self._show_toast(tr('toast.undo_conflict', ', '.join(node_paths or [])))
            return False

        if not undo_snapshot or not node_paths:
            return conflict()
        try:
            if op_type == 'modify':
                path = undo_snapshot['node_path']
                node = hou.node(path)
                if node_paths != [path] or node is None or not restore_parameter(node, undo_snapshot):
                    return conflict()
                self._show_toast(tr('toast.param_restored', undo_snapshot['param_name']))

            elif op_type == 'create':
                count = len(undo_snapshot.get('created_nodes') or ())
                if not undo_created(hou, node_paths, undo_snapshot):
                    return conflict()
                self._show_toast(tr('toast.undo_create', count))

            elif op_type == 'delete':
                parent = hou.node(undo_snapshot['parent_path'])
                path = undo_snapshot['parent_path'].rstrip('/') + '/' + undo_snapshot['node_name']
                guard = undo_snapshot.get('guard')
                if (not guard or parent is None or hou.node(path) is not None
                        or deletion_guard(hou, parent, undo_snapshot) != guard):
                    return conflict()
                new_node = self._restore_node_from_snapshot(hou, undo_snapshot)
                if new_node is None or new_node.path() != path:
                    return conflict()
                self._show_toast(tr('toast.node_restored', path))
            else:
                return conflict()

            self._refresh_node_context()
            return True
        except Exception as e:
            self._show_toast(tr('toast.undo_failed', e))
            return False

    # ---------- Undo All / Keep All 批量操作 ----------

    def _update_batch_bar(self):
        """根据未决操作数量显示/隐藏批量操作栏"""
        # 清理已决的条目（label._decided == True）
        self._pending_ops[:] = [
            entry for entry in self._pending_ops
            if entry[0] and not entry[0]._decided
        ]
        count = len(self._pending_ops)
        if count > 0:
            self._batch_count_label.setText(tr('tune.count', count))
            self._batch_bar.setVisible(True)
        else:
            self._batch_bar.setVisible(False)

        if hasattr(self, '_iteration_panel'):
            self._iteration_panel.refresh()

    def _undo_all_ops(self):
        """撤销所有未决操作（倒序执行，后创建的先撤销）"""
        # 清理已决条目
        self._pending_ops[:] = [
            entry for entry in self._pending_ops
            if entry[0] and not entry[0]._decided
        ]
        if not self._pending_ops:
            self._batch_bar.setVisible(False)
            return
        
        pending = list(reversed(self._pending_ops))
        count = 0
        for entry in pending:
            if not self._undo_operation_card(*entry):
                break  # 保留失败项，并停止撤销可能被其依赖的更早操作。
            count += 1
        self._update_batch_bar()
        if count == len(pending):
            self._show_toast(tr('toast.undo_all', count))
        elif count:
            self._show_toast(tr('toast.undo_partial', count, len(pending) - count))

    def _keep_all_ops(self):
        """保留所有未决操作"""
        self._pending_ops[:] = [
            entry for entry in self._pending_ops
            if entry[0] and not entry[0]._decided
        ]
        if not self._pending_ops:
            self._batch_bar.setVisible(False)
            return
        
        count = 0
        for label, op_type, paths, snapshot in list(self._pending_ops):
            if label._decided:
                continue
            label._on_keep()
            label.collapse_diff()  # ★ 自动折叠 diff 展示区
            count += 1
        
        self._pending_ops.clear()
        self._update_batch_bar()
        if count:
            self._show_toast(f"已保留全部 {count} 个操作")

    @QtCore.Slot(str, str)
    def _on_add_python_shell(self, code: str, result_json: str):
        """处理 execute_python 的专用 UI 展示"""
        try:
            resp = response_for_output(self)
            if not resp:
                return
            
            try:
                data = json.loads(result_json)
            except Exception:
                data = {}
            
            raw_output = data.get('output', '')
            error = data.get('error', '')
            success = data.get('success', True)
            
            # 从格式化的输出中提取执行时间和清理内容
            # 格式: "输出:\n...\n返回值: ...\n执行时间: 0.123s"
            exec_time = 0.0
            clean_parts = []
            
            for line in raw_output.split('\n'):
                time_match = re.match(r'^执行时间:\s*([\d.]+)s$', line.strip())
                if time_match:
                    exec_time = float(time_match.group(1))
                    continue
                # 去掉 "输出:" 前缀
                if line.strip() == '输出:':
                    continue
                clean_parts.append(line)
            
            clean_output = '\n'.join(clean_parts).strip()
            
            widget = PythonShellWidget(
                code=code,
                output=clean_output,
                error=error,
                exec_time=exec_time,
                success=success,
                parent=resp
            )
            # 放入 Python Shell 折叠区块（而非 details_layout）
            resp.add_shell_widget(widget)
            self._scroll_agent_to_bottom()
        except RuntimeError:
            pass  # widget 已被 clear 销毁

    @QtCore.Slot(str, str)
    def _on_add_system_shell(self, command: str, result_json: str):
        """处理 execute_shell 的专用 UI 展示"""
        try:
            resp = response_for_output(self)
            if not resp:
                return

            try:
                data = json.loads(result_json)
            except Exception:
                data = {}

            raw_output = data.get('output', '')
            error = data.get('error', '')
            success = data.get('success', True)
            cwd = data.get('cwd', '')

            # 从输出中提取执行时间和退出码
            exec_time = 0.0
            exit_code = 0
            stdout_parts = []

            for line in raw_output.split('\n'):
                # 匹配 "退出码: 0, 耗时: 0.123s" 或 "⛔ 命令执行失败: 退出码: 1, 耗时: ..."
                time_match = re.search(r'耗时:\s*([\d.]+)s', line)
                code_match = re.search(r'退出码:\s*(\d+)', line)
                if time_match:
                    exec_time = float(time_match.group(1))
                if code_match:
                    exit_code = int(code_match.group(1))
                if time_match or code_match:
                    continue
                # 分离 stdout / stderr
                if line.strip() == '--- stdout ---':
                    continue
                if line.strip() == '--- stderr ---':
                    continue
                stdout_parts.append(line)

            clean_output = '\n'.join(stdout_parts).strip()

            widget = SystemShellWidget(
                command=command,
                output=clean_output,
                error=error,
                exit_code=exit_code,
                exec_time=exec_time,
                success=success,
                cwd=cwd,
                parent=resp
            )
            resp.add_sys_shell_widget(widget)
            self._scroll_agent_to_bottom()
        except RuntimeError:
            pass  # widget 已被 clear 销毁

