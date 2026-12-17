"""按本轮已成功的可见修改决定收尾时需要检查哪张图，不访问 Houdini。"""
import posixpath
import re
from dataclasses import dataclass
from typing import FrozenSet


CAPTURE_TOOLS = _CAPTURE = frozenset({'capture_network', 'capture_viewport', 'visual_review'})
_GRAPH = r'节点图|节点网络|网络图|网络编辑器|\b(?:network editor|node graph)\b'
_VIEW = r'镜头|相机|视口|构图|画面|\b(?:viewport|camera|composition)\b'
_PANEL = re.compile(rf'(?P<graph>{_GRAPH})|(?P<view>{_VIEW})', re.I)
_DENY = re.compile(
    r"(?:不要|不必|不用|禁止|别|无需|跳过|关闭|禁用|不允许|不需要|不)[^，。；\n]{0,32}"
    r"(?:截取|截(?:[一张个下]*[图屏]|节点图|网络图|视口|镜头|相机)|抓图|看图|视觉验收|视觉检查|发图|发送.{0,8}(?:图像|图片|画面))|"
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
_VISUAL_GOAL = re.compile(r'建模|模型外观|几何形状|造型|构图|地形|材质|灯光|照明|相机|镜头|渲染效果|视觉效果|散布|烟雾|外观|\b(?:modeling|modelling|lookdev|geometry|shading|lighting|camera|composition|terrain|material|scatter)\b', re.I)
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


class VisualAcceptance:
    def __init__(self, supports_vision, user_message, allowed_tools=None):
        self.vision = supports_vision
        self.allowed_tools = frozenset(_CAPTURE if allowed_tools is None else allowed_tools)
        self.visual_goal = bool(_VISUAL_GOAL.search(user_message or ''))
        self.attempted = set()
        self.unavailable = {}
        self._last_key = None

    def _pending(self, history):
        # 用面板和目标作为键；同一网络连续修改只需要最后一张图。
        pending = {}
        for idx, entry in enumerate(history):
            name = entry.get('tool_name')
            args, res = entry.get('arguments') or {}, entry.get('result') or {}
            if not isinstance(res, dict) or not isinstance(args, dict):
                continue
            if name in _CAPTURE:
                if self.vision and res.get('success') and res.get('_viewport_image'):
                    for key in list(pending):
                        panel, target, viewport = key
                        if panel == 'graph' and name == 'capture_network':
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
            if name == 'set_viewport_camera':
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
                elif self.visual_goal:
                    pending['view', None, None] = idx
            elif name == 'set_display_flag' or (name in _SCENE_WRITES and self.visual_goal):
                pending['view', None, None] = idx
        return {key: idx for key, idx in pending.items()
                if ('capture_network' if key[0] == 'graph' else 'capture_viewport') in self.allowed_tools}

    def next_capture(self, history):
        if not self.vision or len(self.attempted) >= 3:
            return None
        for (panel, target, viewport), idx in self._pending(history).items():
            key = (panel, target, viewport, idx)
            if key in self.attempted:
                continue
            self.attempted.add(key)
            self._last_key = key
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
        if not pending:
            return ''
        labels = [('网络图 ' + target if panel == 'graph' else ('镜头 ' + target if target else '视口'))
                  + (f'（{viewport}）' if viewport else '') for panel, target, viewport in pending]
        why = '当前模型不支持图片' if not self.vision else '未取得最后一次修改后的对应画面'
        if self.vision and any((*key, idx) in self.unavailable for key, idx in pending.items()):
            why = '所需截图未能完成，请查看工具回执'
        return '\n\n未完成视觉验收（' + '、'.join(labels[:6]) + '）：' + why + '。'
