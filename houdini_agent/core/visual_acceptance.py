"""按本轮已成功的可见修改决定收尾时需要检查哪张图，不访问 Houdini。"""
import ast
import posixpath
import re
from dataclasses import dataclass
from typing import FrozenSet


CAPTURE_TOOLS = _CAPTURE = frozenset({'capture_network', 'capture_viewport', 'visual_review', 'visual_trial', 'preview_fx_motion', 'preview_fx_versions'})
_GRAPH = r'节点图|节点网络|网络图|网络编辑器|\b(?:network editor|node graph)\b'
_VIEW = r'镜头|相机|视口|构图|画面|\b(?:viewport|camera|composition)\b'
_PANEL = re.compile(rf'(?P<graph>{_GRAPH})|(?P<view>{_VIEW})', re.I)
_DENY = re.compile(
    r"(?:不要|不必|不用|禁止|别|无需|跳过|关闭|禁用|不允许|不需要|不)[^，。；\n]{0,32}"
    r"(?:预览|对比图|截取|截(?:[一张个下]*[图屏]|节点图|网络图|视口|镜头|相机)|抓图|看图|视觉验收|视觉检查|发图|发送.{0,8}(?:图像|图片|画面))|"
    r"\b(?:no|never|without|skip|disable|don['’]t|do not)\b[^.\n]{0,45}"
    r"\b(?:screen[ -]?shots?|screen[ -]?captures?|captures?|images?|visual (?:review|checks?))\b", re.I)
# Match an instruction, not the mere mention of a screenshot feature. Work clause by
# clause so that “调整镜头，请截图，只截节点图” cannot grant access to the camera.
_CLAUSES = re.compile(r'[，,。.!！?？；;\n]+')
_INFORMATIONAL = re.compile(
    r'怎么|如何|怎样|教程|说明|功能|设置|参数|是什么意思|\b(?:how|explain|tutorial|documentation|settings)\b', re.I)
_SHOT = r'(?:截[一张个下]*[图屏]|抓图)'
_REQUEST = re.compile(
    rf'^{_SHOT}(?:吧|给我)?$|(?:请|帮我|给我|麻烦|然后|并|再|只|仅)(?:做一次|进行)?'
    rf'(?:{_SHOT}|视觉验收|视觉检查)|'
    rf'(?:截取?|看看|看一下|只看|仅看|展示|检查)(?:一下)?(?:当前|这个|此处的)?(?:{_GRAPH}|{_VIEW})|'
    r'\b(?:take|show|capture|inspect|review|look at)\b.{0,32}'
    r'\b(?:screen[ -]?shot|viewport|composition|network editor|node graph|camera view)\b', re.I)
_ONLY = re.compile(rf'(?:只|仅)(?:需|要)?(?:截|看|抓图|展示|(?={_GRAPH}|{_VIEW}))|\bonly\b', re.I)
_VISUAL_GOAL = re.compile(r'建模|模型外观|几何形状|造型|构图|地形|材质|灯光|照明|相机|镜头|渲染效果|视觉效果|散布|烟雾|外观|形态|外形|模型大小|模型形状|火焰|流体|飞沫|翻卷|水花|视觉调参|视觉对比|pyro|flip|smoke|silhouette|appearance|\b(?:modeling|modelling|lookdev|geometry|shading|lighting|camera|composition|terrain|material|scatter)\b', re.I)
_GRAPH_WRITES = {'layout_nodes', 'set_node_position', 'create_network_box', 'add_nodes_to_box',
                 'set_network_box_comment', 'connect_nodes', 'disconnect_nodes', 'create_node',
                 'create_nodes_batch', 'create_wrangle_node', 'create_named_null', 'copy_node', 'rename_node', 'delete_node'}
_SCENE_WRITES = {'create_node', 'create_nodes_batch', 'create_wrangle_node', 'set_node_parameter',
                 'batch_set_parameters', 'connect_nodes', 'disconnect_nodes', 'set_node_flags', 'set_display_flag'}


@dataclass(frozen=True)
class CapturePermission:
    allowed_tools: FrozenSet[str]
    auto_gate: bool


def capture_permission_for_request(enabled, message, mode='agent'):
    """Resolve the current user's turn, never history, against the personal preference."""
    text = (message or '').strip()
    automatic = bool(enabled and mode in ('agent', 'plan_executing'))
    if _DENY.search(text):
        return CapturePermission(frozenset(), False)

    requests, restrictions = [], []
    for clause in _CLAUSES.split(text):
        clause = clause.strip()
        if _INFORMATIONAL.search(clause):
            continue
        instruction = _REQUEST.search(clause)
        if instruction:
            requests.append(clause[instruction.start():])
        only = _ONLY.search(clause)
        if only:
            # English also permits a trailing qualifier ("node graph only").
            restrictions.append(clause[only.start():] if only.end() < len(clause) else clause)
    if not requests and not automatic:
        return CapturePermission(frozenset(), False)

    # A narrow instruction caps automatic review too. A qualified but unknown
    # panel must not fall back to authorizing every capture tool.
    tools = set()
    for target in restrictions or requests:
        panel = _PANEL.search(target)
        if panel:
            tools.add('capture_network' if panel.lastgroup == 'graph' else 'capture_viewport')
    allowed = frozenset(tools) if tools or restrictions else CAPTURE_TOOLS
    return CapturePermission(allowed, bool(allowed and automatic))


def allow_capture_for_request(enabled, message):
    """Boolean compatibility API; new run paths retain the full permission."""
    return bool(capture_permission_for_request(enabled, message).allowed_tools)


def _hom_edit(args, result):
    """Ignore pagination and plain queries. Include ordinary HOM setters and structural changes."""
    if args.get("page", 1) != 1:
        return False
    if args.get("hom_checks") or result.get("_node_changes"):
        return True
    code = args.get("code")
    if not code:  # Redacted host history can omit the script.
        return True
    try:
        tree = ast.parse(code)
    except (TypeError, SyntaxError, ValueError, RecursionError):
        return False
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and
               n.func.attr.startswith(("set", "create", "destroy", "delete", "insert", "move",
                                       "copy", "layout", "bypass", "change", "remove", "pressButton"))
               for n in ast.walk(tree))


class VisualAcceptance:
    def __init__(self, supports_vision, user_message, allowed_tools=None, record_fx=None):
        from .fx_quality import FXReview
        self.fx = FXReview(user_message, record_fx)
        self.vision = supports_vision
        self.allowed_tools = frozenset(_CAPTURE if allowed_tools is None else allowed_tools)
        from houdini_agent.utils.artist_intent import is_artist_request
        from houdini_agent.utils.request_labels import TEST_LABEL
        goal = TEST_LABEL.sub(" ", user_message or "")
        self.visual_goal = bool(_VISUAL_GOAL.search(goal)) or is_artist_request(goal)
        self.attempted = set()
        self.unavailable = {}
        self._last_key = None
        self._baseline = None

    def annotate(self, name, result, history):
        """Label ordinary before/after pairs without retaining another copy of the pixels."""
        if self.vision:
            self.fx.observe(name, result, len(history), history)
        if (name not in ('visual_review', 'capture_viewport') or not self.vision
                or not result.get('success') or not result.get('_viewport_image')):
            return
        if self.fx.route and result.get("fx_freshness") in ("manual_unknown", "stale"):
            result["comparison"] = "inconclusive"
            result["_image_prompt"] += " Update unverified. Do not use this as a baseline or proof of improvement."
            return
        fp = result.get("fingerprint") or {}
        if not fp:
            return
        original = result.get("_image_prompt") or "Inspect the delivered viewport against the user's goal."
        if self._baseline is None:
            self._baseline = (dict(fp), len(history))
            result["_image_prompt"] = original + " First viewport observation in this run. Only use as baseline for later edits."
            return
        before, index = self._baseline
        edited = any(e.get("tool_name") in _SCENE_WRITES | {"execute_python", "set_viewport_camera"}
                     and (e.get("result") or {}).get("success") and not (e.get("arguments") or {}).get("dry_run")
                     and (e.get("tool_name") != "execute_python" or _hom_edit(e.get("arguments") or {}, e["result"]))
                     for e in history[index:])
        if not edited:
            return
        fields = ("frame", "viewport", "camera_mode", "resolution", "view_signature")
        matches = (all(before.get(k) not in (None, "", []) and before.get(k) == fp.get(k) for k in fields)
                   and before.get("camera_path") == fp.get("camera_path")
                   and before.get("target_path") == fp.get("target_path"))
        result["comparison"] = "matching_view" if matches else "inconclusive"
        result["_image_prompt"] = original + (
            " Same view and frame as first image. Compare only if both images and target are visible. "
            "Describe improvement, regression or uncertainty against the requested goal."
            if matches else " Frame, target or view mismatch/unknown. Do not claim a like-for-like improvement.")

    def _pending(self, history):
        # 用面板和目标作为键；同一网络连续修改只需要最后一张图。
        pending = {}
        for idx, entry in enumerate(history):
            name = entry.get('tool_name')
            args, res = entry.get('arguments') or {}, entry.get('result') or {}
            if not isinstance(res, dict) or not isinstance(args, dict):
                continue
            if name in _CAPTURE:
                if self.fx.route and res.get('fx_freshness') in ('manual_unknown', 'stale'):
                    continue
                if self.vision and res.get('success') and res.get('_viewport_image'):
                    from .fx_stages import capture_targets
                    targets, _ = capture_targets(name, args, res)
                    for key in list(pending):
                        panel, target, viewport = key
                        if panel == 'motion' and name == 'preview_fx_motion':
                            if target in targets:
                                del pending[key]
                        elif panel == 'study' and name == 'preview_fx_versions':
                            if set(target).issubset(targets):
                                del pending[key]
                        elif panel == 'graph' and name == 'capture_network':
                            # 同一网络内的局部截图不证明整个布局；当前视图可能裁掉目标节点。
                            if (res.get('network_path') == target and not args.get('node_paths')
                                    and args.get('framing', 'fit') == 'fit'):
                                del pending[key]
                        elif panel in ('view', 'camera', 'switch') and name in ('capture_viewport', 'visual_review'):
                            fp = res.get('fingerprint') or {}
                            if (fp and (target is None or fp.get('camera_path') == target)
                                    and (viewport is None or fp.get('viewport') == viewport)):
                                del pending[key]
                continue
            if not res.get('success') or args.get('dry_run') or res.get('dry_run'):
                continue
            v = res.get('verification') or {}
            path = args.get('node_path') or args.get('to_path') or v.get('node_path') or ''
            if name == 'build_fx_branch' and res.get('scene_changed'):
                output = (res.get('data') or {}).get('node_path')
                if output:
                    pending['motion', output, None] = idx
                continue
            if name == 'fx_versions' and args.get('action') == 'restore':
                pending['view', None, None] = idx
                continue
            if name in ('build_fx_study', 'revise_fx_layer'):
                paths = tuple(p for p in v.get('created_paths', []) if isinstance(p, str)
                              and re.fullmatch(r'/obj/[a-zA-Z0-9_]+', p))
                base = args.get('base_path') if name == 'build_fx_study' else path
                if paths and len(paths) < 3 and base:
                    paths = (base,) + paths
                if 1 <= len(paths) <= 3:
                    pending['study', paths, None] = idx
                continue
            changes = res.get('_node_changes') or {}
            for changed in (changes.get('created') or []) + (changes.get('deleted') or []):
                changed_path = changed.get('path') if isinstance(changed, dict) else None
                if isinstance(changed_path, str) and changed_path.startswith('/'):
                    pending['graph', posixpath.dirname(changed_path), None] = idx
            if name in _GRAPH_WRITES:
                paths = [p['path'] for p in v.get('actual_positions', []) if isinstance(p, dict) and p.get('path')]
                if name == 'layout_nodes' and args.get('node_paths'):
                    specified = args['node_paths']
                    paths.extend(specified if isinstance(specified, list) else specified.split(','))
                parents = {posixpath.dirname(p.strip()) for p in paths if isinstance(p, str) and p.strip().startswith('/')}
                if not parents:
                    parent = (v.get('network_path') or res.get('network_path') or args.get('network_path')
                              or v.get('parent_path') or args.get('parent_path') or args.get('dest_network'))
                    if not parent:
                        parent = posixpath.dirname(path) if isinstance(path, str) else ''
                    if isinstance(parent, str) and parent.startswith('/'):
                        parents.add(parent)
                for parent in sorted(parents):
                    pending['graph', parent, None] = idx
            if name == "execute_python" and _hom_edit(args, res):
                # A HOM parameter edit has no created/deleted-node snapshot.
                if self.visual_goal:
                    pending['view', None, None] = idx
                for check in args.get('hom_checks') or ():
                    if isinstance(check, dict) and (check.get('new_node') or 'input_index' in check):
                        parent = posixpath.dirname(check.get('node_path', ''))
                        if parent.startswith('/'):
                            pending['graph', parent, None] = idx
            elif name == 'set_viewport_camera':
                viewport = v.get('viewport')
                camera = v.get('camera_path') or args.get('camera_path') or ''
                for key in list(pending):
                    if key[0] == 'switch' and key[2] == viewport:
                        del pending[key]
                pending['switch', camera, viewport] = idx
            elif name in {'set_node_parameter', 'batch_set_parameters'}:
                parm = str(args.get('param_name', '')).lower()
                # 路径写入应回读路径；不因用户提到“地形”等场景名词而打开视口。
                if any(word in parm for word in ('file', 'path', 'cache', 'directory')):
                    continue
                cameras = set(res.get('camera_paths') or [])
                if res.get('camera_path'):
                    cameras.add(res['camera_path'])
                if parm in {'focal', 'aperture', 'fstop', 'focus'} and not cameras:
                    if name == 'batch_set_parameters':
                        cameras.update(p['path'] for p in (res.get('data') or {}).get('set', []) if p.get('path'))
                    elif path:
                        cameras.add(path)
                if cameras:
                    for camera in sorted(cameras):
                        pending['camera', camera, None] = idx
                elif self.visual_goal or res.get('visual_choice'):
                    pending['view', None, None] = idx
            elif name == 'set_display_flag' or (name in _SCENE_WRITES and self.visual_goal):
                pending['view', None, None] = idx
        return {key: idx for key, idx in pending.items()
                if {'graph': 'capture_network', 'study': 'preview_fx_versions', 'motion': 'preview_fx_motion'}.get(key[0], 'capture_viewport') in self.allowed_tools}

    def next_capture(self, history):
        if not self.vision or len(self.attempted) >= 3:
            return None
        pending = self._pending(history).items()
        if self.fx.route:
            pending = sorted(pending, key=lambda item: item[0][0] == "graph")
        for (panel, target, viewport), idx in pending:
            key = (panel, target, viewport, idx)
            if key in self.attempted:
                continue
            self.attempted.add(key)
            self._last_key = key
            if panel == 'motion':
                return 'preview_fx_motion', {'node_paths': [target]}
            if panel == 'study':
                return 'preview_fx_versions', {'node_paths': list(target)}
            if panel == 'graph':
                return 'capture_network', {'network_path': target}
            args = {'expected_camera_path': target} if target is not None else {}
            if viewport is not None:
                args['expected_viewport'] = viewport
            return 'capture_viewport', args
        return None

    def note_unavailable(self, name, reason):
        self.unavailable[self._last_key] = str(reason or '')[:160]

    def notice(self, history):
        pending = self._pending(history)
        note = ("\n\n制作复核待办：" + self.fx.issue + "，暂不能确认效果达标。") if self.fx.issue else ""
        if self.fx.route:
            from .fx_quality import _writes
            self.fx.stages.sync(history, _writes)
            if self.fx.best:
                note += "\n\n参考指标较优候选 " + self.fx.best["best_observed"] + "。仅为采样比较，仍需核对实际画面。"
            outstanding = self.fx.stages.outstanding()
            if outstanding and outstanding not in note:
                note += "\n\n" + outstanding
        if not pending:
            return note
        labels = [('多帧预览 ' + target if panel == 'motion' else '点代理预览 ' + ', '.join(target) if panel == 'study' else '网络图 ' + target if panel == 'graph' else ('镜头 ' + target if target else '视口'))
                  + (f'（{viewport}）' if viewport else '') for panel, target, viewport in pending]
        why = '当前模型不支持图片' if not self.vision else '未取得最后一次修改后的对应画面'
        if self.vision and any((*key, idx) in self.unavailable for key, idx in pending.items()):
            why = '所需截图未能完成，请查看工具回执'
        return note + '\n\n未完成视觉验收（' + '、'.join(labels[:6]) + '）：' + why + '。'


class VisualTrials:
    """One run owns the candidates. No screenshots, SOP objects or choices cross runs."""
    def __init__(self):
        self.count = 0
        self.pending = None
        self.blocked = False

    def dispatch(self, name, args, execute, *, allowed, mutating):
        if self.blocked and mutating:
            return {"success": False, "error": "Trial restore failed. Stop writes and inspect the scene.",
                    "scene_consistency": "unknown", "replay_safe": False}
        if "_visual_baseline" in args:
            return {"success": False, "error": "Reserved visual trial state"}
        if name == "visual_trial":
            if not allowed or self.count >= 2:
                return {"success": False, "error": "Visual trials unavailable or two-round budget exhausted"}
            self.count += 1
            self.pending = None
            result = execute(args)
            if result.get("restore_succeeded") is False or result.get("scene_consistency") == "unknown":
                self.blocked = True
            elif result.get("success") and result.get("_viewport_image") and result.get("restore_succeeded"):
                self.pending = result.get("trial")
            return result
        trial = self.pending
        matches = (name == "set_node_parameter" and trial and trial.get("values")
                   and trial["node_path"] == args.get("node_path") and trial["param_name"] == args.get("param_name"))
        if "visual_choice" in args or matches:
            choice = args.get("visual_choice")
            if (not allowed or not matches or not isinstance(choice, dict)
                    or set(choice) != {"trial_id", "observation"} or choice["trial_id"] != trial["trial_id"]
                    or not isinstance(choice["observation"], str) or not choice["observation"].strip()
                    or len(choice["observation"]) > 400 or type(args.get("value")) not in (float, int)
                    or args["value"] not in trial["values"]):
                return {"success": False, "error": "Use a tested candidate and its current visual_choice with frame evidence."}
            args = dict(args, _visual_baseline=trial)
        if mutating and not (name == "save_hip" and args.get("checkpoint") is True):
            self.pending = None
        result = execute(args)
        if matches and result.get("success") and not trial.get("rollback"):
            observed = (result.get("verification") or {}).get("actual_value")
            if type(observed) in (float, int):
                # Only the just-applied parameter can be reverted. The host checks
                # scene identity and the actual value again before the next write.
                self.pending = dict(trial, baseline=observed, values=[trial["baseline"]], rollback=True)
        return result
