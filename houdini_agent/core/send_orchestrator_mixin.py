# -*- coding: utf-8 -*-
"""Send/run orchestration for AITab: _on_send, tool selection, and _run_agent."""

import logging
import re
import threading
import traceback

from typing import List

from houdini_agent.qt_compat import QtWidgets, is_qobject_alive
from houdini_agent.core.agent_execution import ExecutionEvents, execute_agent_request
from houdini_agent.core.runtime_state_mixin import run_admission_closed
from houdini_agent.core.turn_constraints import (
    READ_ONLY_INTENTS, conflicts, new_user_goal, pause_pending, pending_paused, restrictions, scoped_candidate,
    may_draft, task_intent, withdraws_task,
)
from houdini_agent.core.visual_acceptance import capture_permission_for_request
from houdini_agent.ui.i18n import tr
from houdini_agent.utils.ai_client import (
    AIClient,
    DEFAULT_AGENT_MAX_ITERATIONS,
    DEFAULT_AGENT_MAX_TOOL_CALLS,
)
from houdini_agent.utils.ultra_optimizer import UltraOptimizer
from houdini_agent.utils.visual_review_settings import is_auto_visual_review_enabled
from houdini_agent.utils.token_optimizer import DynamicContextSection, message_content_text
from houdini_agent.core.agent_request_assembly import (
    build_context,
    finalize_context_request,
    ToolExposureState,
    has_prior_completed_turn,
    prepare_history_for_request,
    render_context,
    strip_ephemeral_context,
)
from houdini_agent.utils.plan_manager import (
    PLAN_TOOL_UPDATE_STEP,
)


_HOST_CONTEXT = ('[Auto-read: ', '[Network structure]\n', '[Selected nodes]\n', '[Plan Confirmed] ',
                 '[Execution Check]', '[Compacted Context Summary]')


def _last_submission(history):
    """Host-supplied context and tool receipts are never user submissions."""
    for entry in reversed(history):
        if entry.get('role') == 'user' and not entry.get('_agent_internal'):
            content = entry.get('content')
            if not (isinstance(content, str) and content.startswith(_HOST_CONTEXT)):
                return entry


_ACK = r'(?:好的?|可以|行|没问题|确认|ok|yes)'
_REFERENCE = (
    r'(?:(?:你|我们)?(?:刚才|之前|上面|上次|前面|这个|原来|刚刚)(?:你)?(?:说|提|讲|定)?的?'
    r'(?:(?:那[个套]|这[个套])?(?:方案|计划|步骤|思路|任务|操作|建议|方法|办法))?|你说的?(?:方案|建议)?|方案|计划|步骤)'
)
_CONTINUE = re.compile(
    rf'(?:{_ACK}|(?:{_ACK}[，, ]*)?(?:那就?|就|还是)?(?:请你?|麻烦你?)?(?:现在|直接|先)?'
    rf'(?:(?:继续|接着)(?:(?:把|完成|做完)?{_REFERENCE})?|'
    rf'(?:(?:继续|接着)[，, ]*)?(?:按|按照|照|依照){_REFERENCE}|'
    r'开始|执行|下一步|就这样|照做|(?:其余|其他)(?:照旧|不变)|go ahead|continue|proceed)'
    r'(?:继续|接着|往下)?(?:做完|做|办|来|执行|操作|下一步|完成|推进)?)(?:一下)?(?:吧|啊)?[。.!！ ]*', re.I)
_CLAUSE = re.compile(r'[，,。；;！!\n]|不过|只是|但是?|而是|然后|(?=只[查读看需]|仅[查读看需])|\bbut\b', re.I)
_NEGATIVE = re.compile(
    r'(?<![分特识区])别|(?<!要)不要|不用|不想|不许|禁止|先不|暂不|无需|(?<!能)不能|不需要|勿|不(?=删|改|做|连|接|保存|执行|创建)|'
    r"不是|取消|暂停|停止|\b(?:do not|don['’]t|never|without|avoid)\b", re.I)
_READ_ONLY = re.compile(r'只读|改看|(?:只|仅)(?:检查|查|看|读|预览|分析|诊断)|\bread.only\b', re.I)
_INSPECTION = re.compile(r'^(?:先|请|帮我|再)*(?:检查|查[看询]|看看|诊断|排查)')
_REVISION = re.compile(
    r'(?:把|将)?(?:目标|名字?|名称|数值|值|间距|数量|颜色|尺寸|大小|路径|端口|方向|速度|参数)?'
    r'(?:改|换|调)(?:成|为|到)\s*[-+./\w:]+(?:\s*(?:个|帧|米|%))?', re.ASCII)
_NODE_PATH = re.compile(
    r'(?<![a-zA-Z0-9_./])/(?:obj|stage|mat|out|tasks|ch|img|cop|shop)(?:/[a-zA-Z0-9_]+)+(?![a-zA-Z0-9_./])')
_RETARGET = re.compile(
    rf'(?:不是\s*(?P<old>{_NODE_PATH.pattern})\s*[,，]?\s*(?:而)?是|'
    r'(?:(?:刚才|刚刚|上面|前面|上一条)的?)?'
    r'(?P<correction>更正|不对|(?:路径|节点|目标)?(?:说|写|弄)?错了)?[，,：:\s]*'
    r'(?:把|将)?(?P<role>目标|对象|节点|路径|上游|下游)?\s*'
    r'(?P<verb>改[成到为]|换[成到为]|改看|应该是|是|用))'
    rf'\s*(?P<new>{_NODE_PATH.pattern})[。！! ]*')
# Some intent groups share writes (e.g. rename/delete, create/connect).
# Removing a negative clause alone does not remove these sibling schemas.
_WRITE_EXCLUSIONS = (
    (r'删|移除|清除|delete|remove', r'delete_|remove_'),
    (r'改名|重命名|rename', r'rename_'),
    (r'保存|另存|save', r'save_'),
    (r'断开|disconnect', r'disconnect_'),
    (r'连接|[连接牵拉]一?[条根]?线|(?<!dis)connect|wire', r'connect_'),
    (r'创建|新建|生成|create', r'create_'),
    (r'布局|移动|位置|layout|move', r'layout_|set_node_position'),
    (r'(?:修改|调整|设|改|动|写).{0,24}参数|parm|parameter', r'(?:set|batch|upsert|insert|remove)_.*(?:parameter|multiparm)'),
    (r'脚本|代码|python|script', r'execute_python|execute_shell|create_wrangle_node'),
)
_UNRESOLVED = re.compile(
    r'[?？]|还是|或|二选一|哪个|哪种|请确认|已(?:经)?(?:完成|执行)|取消|失败|超时|报错|无法|你确定|'
    r'\[(?:error|stopped)\]|\b(?:failed|cancelled|completed)\b', re.I)
_RISK = re.compile(
    r'删|移除|清空|覆盖|保存|另存|脚本|执行代码|命令行|上传|发布|记住|delete|remove_|save_|shell|overwrite', re.I)
_WIRE = re.compile(r'接起来|连起来|接到|连到|接上(?!次)|(?:节点|\bsop\b|/obj/).{0,36}?(?:连|接|拉|牵)一?[条根]线', re.I)
_PROPOSAL = re.compile(
    r"(?:我(?:会|将|准备|打算)?(?:使用|调用|用)|I(?: will|[’']ll) use)\s*`?([a-z]+_[a-z_]+)", re.I)


def _routing_anchor(tab, current):
    """GUI thread only. Bind the last explicit turn to this live session and HIP."""
    identity = getattr(tab, '_operation_identity', lambda: {})()
    scene = identity.get('scene_id')
    session = getattr(tab, '_agent_session_id', None)
    previous = getattr(tab, '_routing_anchor', None)
    if not session or not scene or scene == 'unknown' or not identity.get('hip_path') or withdraws_task(current):
        tab._routing_anchor = None
    elif not _is_followup(current):
        tab._routing_anchor = (session, scene, hash(current))
    elif previous and previous[:2] == (session, scene):
        return previous[2]
    else:
        tab._routing_anchor = None
    return None


def _clauses(text):
    positive, negative = [], []
    for part in _CLAUSE.split(text):
        match = _NEGATIVE.search(part)
        if match:
            negative.append(part[match.end():])
            part = part[:match.start()]
        if part.strip() not in ('', '先', '请', '这次'):
            positive.append(part.strip())
    return positive, negative


def _target_change(text):
    """A node reference can correct a task, but cannot introduce another action."""
    if '/' not in text:
        return None
    parts = re.split(r'[,，]', text.strip())
    if len(parts) > 1 and _CONTINUE.fullmatch(parts[-1].strip()):
        parts.pop()
    if len(parts) > 1 and _CONTINUE.fullmatch(parts[0].strip().lstrip('仍')):
        parts.pop(0)
    change = _RETARGET.fullmatch(','.join(parts).strip())
    if change and (change['verb'] not in ('是', '用') or change['correction'] or change['role']):
        return change
    return None


def _matches_target(change, task):
    targets = set(_NODE_PATH.findall(task))
    if change['old'] and (change['old'] not in targets or change['old'] == change['new']):
        return False
    if change['verb'] == '改看' and not _INSPECTION.search(task):
        return False
    if change['role'] in ('上游', '下游'):
        return len(targets) == 2 and bool(re.search(r'连接|连到|接到', task))
    if not targets:
        return bool(re.search(r'节点|选中|参数|连接|接线', task))
    return len(targets) == 1


def _selection_limits(text, prior_task):
    # A validated "not A, B" replaces a reference, not an action. The prior
    # task's denials still apply and execution is gated separately below.
    if prior_task and _target_change(text) and not withdraws_task(text):
        return frozenset()
    return restrictions(text)


def _is_followup(text):
    if withdraws_task(text):
        return False
    if _CONTINUE.fullmatch(text) or _target_change(text):
        return True
    positive, _ = _clauses(text)
    if len(positive) > 1 and positive[0] in ('不对', '更正', '说错了'):
        positive = positive[1:]
        if all(_REVISION.fullmatch(part) for part in positive):
            return True
    return (any(_CONTINUE.fullmatch(part) for part in positive)
            and all(_CONTINUE.fullmatch(part) or _REVISION.fullmatch(part) for part in positive))


def _selection_context(text, history, prior_task=None):
    """Build routing hints only. Never use historical text as permission."""
    current = text.split('\nFX context ', 1)[0].strip()
    follow = _is_followup(current)
    inspection = None
    if follow:
        prior = _previous_task(history, current=current) if prior_task is None else prior_task
        # Paths and correction verbs (e.g. 改成) are not tool requests. Only
        # the preselection copy loses paths; preserve actual messages and limits.
        task = []
        parts = [current] + prior.splitlines()
        for part in parts:
            change = _target_change(part)
            if not change:
                task.append(part)
            elif change['verb'] == '改看':
                inspection = part
        text = text + prior if len(task) == len(parts) else _NODE_PATH.sub('', '\n'.join(task))
    positive, negative = _clauses(text)
    if follow:
        positive = [part for part in positive if not _REVISION.fullmatch(part)]
    if negative or follow:
        text = '\n'.join(positive)
    text = re.sub(r'(?:继续|接着)?改[成为](?=查|看|检查|诊断|整理|创建|搜索)', '', text)
    text = re.sub(r'(?:修改|调整|更改|设置)(?=(?:节点|网络图)?(?:布局|位置|分组|排列|接线|连接))', '', text)
    if re.search(r'报错|出错|排查|没(?:有)?生效|不生效|没反应|失败了', text):
        text += '\n诊断'
    if _WIRE.search(text):
        text += '\n连接'
    if inspection:
        positive = [inspection]
    return text, '\n'.join(negative).lower(), positive


def _scope_selection(reg, selected, mode, positive, negative, limits):
    """Filter only the initial candidates. Keep independent affirmative clauses."""
    read = [p for p in positive if _READ_ONLY.search(p) or (negative and _INSPECTION.search(p))]
    if not read and not negative and not limits:
        return selected
    no_writes = re.search(
        r'^\s*(?:再|做任何|进行任何)?(?:写入|改动?|修改|动|执行|操作)(?:原?场景|节点)?了?\s*$',
        negative, re.M)
    if read or no_writes:
        allowed = reg.get_tool_names_for_mode('ask') | {'create_plan', 'ask_question', 'update_plan_step'}
        other = '\n'.join(p for p in positive if p not in read and not _CONTINUE.fullmatch(p)
                          and not p.startswith('FX context '))
        if read and other and not no_writes:
            allowed.update(t['function']['name'] for t in reg.select_tools_for_request(other, mode=mode))
        selected = [t for t in selected if t['function']['name'] in allowed]
    blocked = set(re.findall(r'[a-z0-9_]+', negative))
    negative = re.sub(r'[a-z]\w*_\w+', '', negative, flags=re.ASCII)
    if _WIRE.search(negative):
        blocked.add('connect_nodes')
    for action, pattern in _WRITE_EXCLUSIONS:
        if re.search(action, negative):
            blocked.update(t['function']['name'] for t in selected if re.match(pattern, t['function']['name']))
    def available(name):
        meta = reg.get_meta(name)
        if mode == 'plan_planning' and name == 'create_plan':
            return not conflicts(name, None, meta, limits)
        return (not conflicts(name, None, meta, limits)
                and (name not in blocked or scoped_candidate(name, meta, limits)))

    return [t for t in selected if available(t['function']['name'])]


def _previous_task(history, anchor=None, current='', inherited=None):
    # Only user text and explicit assistant proposals are routing hints.
    seen = 0
    proposed = []
    constraints = []
    replied = False
    for message in reversed(history):
        content = message.get('content')
        if message.get('role') == 'assistant' and seen and isinstance(content, str):
            reply = strip_ephemeral_context(content).strip()
            if _UNRESOLVED.search(reply):
                return ''
            replied = replied or bool(reply)
            proposed.extend(_PROPOSAL.findall(reply[:2000]))
        if message.get('role') != 'user' or message.get('_agent_internal'):
            continue
        previous = strip_ephemeral_context(message_content_text(content)).strip()
        if previous.startswith(_HOST_CONTEXT):
            continue
        seen += 1
        if seen == 1:
            continue
        if seen > 5 or not replied or len(previous) > 2000:
            break
        if _is_followup(previous):
            if not _CONTINUE.fullmatch(previous):
                constraints.append(previous)
            replied = False
            continue
        if anchor is not None and hash(previous) != anchor:
            break
        positive = '\n'.join(_clauses(previous)[0])
        changes = [change for change in map(_target_change, [current] + constraints) if change]
        if any(not _matches_target(change, positive) for change in changes):
            break
        # Only omit a risky action when the current turn explicitly cancels
        # that same action. Do not revive a proposed script from that plan.
        if _RISK.search(positive):
            denied = '\n'.join(_clauses('\n'.join([current] + constraints))[1])
            cancelled = set(_RISK.findall(denied))
            if not set(_RISK.findall(positive)) <= cancelled:
                break
            previous = '\n'.join(part for part in re.split(r'并且?|然后|[，,。；;\n]', previous)
                                 if not _RISK.search(part))
            positive = '\n'.join(_clauses(previous)[0])
            proposed.clear()
        if (not positive or withdraws_task(previous)
                or _UNRESOLVED.search(positive) or 'python' in positive.lower()):
            break
        if any(_RISK.search(name) for name in proposed):
            break
        if changes or _NEGATIVE.search(previous) or constraints or _NEGATIVE.search(current):
            proposed.clear()
        if inherited is not None:
            for text in [previous] + constraints:
                inherited.update(restrictions(text))
        return '\n' + '\n'.join([previous] + constraints + proposed[:3])
    return ''


def _confirmed_plan_tools(base_tools: List[dict]) -> List[dict]:
    tools = list(base_tools)
    names = {tool.get('function', {}).get('name') for tool in tools}
    if PLAN_TOOL_UPDATE_STEP.get('function', {}).get('name') not in names:
        tools.append(PLAN_TOOL_UPDATE_STEP)
    return tools


class SendOrchestratorMixin:
    def _start_agent_run(
        self,
        agent_params_overrides: dict = None,
        inject_scene: bool = True,
        user_message: str = None,
    ):
        """启动一次 Agent/Plan 执行，共享运行前准备逻辑。

        普通 Agent 与 Plan 执行阶段都必须走这里，避免 Plan copy 一套
        update-mode 快照、UI 状态、参数收集和线程启动逻辑。
        """
        # 先记录用户/hip 原始 Update Mode。后续 Cook Guard 临时 Manual
        # 不能被误判为用户持久 Manual。
        if run_admission_closed(self):
            return
        try:
            SendOrchestratorMixin._prepare_and_start(self, agent_params_overrides, inject_scene, user_message)
        except Exception as exc:
            if getattr(self, '_agent_session_id', None) is None:
                raise
            self._on_agent_error(str(exc))

    def _prepare_and_start(self, agent_params_overrides, inject_scene, user_message):
        self._capture_pre_agent_update_mode()
        self._remember_memory_calls = 0

        if inject_scene:
            self._auto_inject_scene_read()

        self._update_context_stats()

        # 开始运行（先设置状态，再创建回复块）
        self._set_running(True)

        # 创建 AI 回复块（必须在 _set_running 之后，否则会被清除）
        self._add_ai_response()
        self._agent_response = self._current_response
        self._start_active_aurora()

        agent_params = {
            'provider': self._current_provider(),
            'model': self.model_combo.currentText(),
            'use_web': self.web_check.isChecked(),
            'use_agent': self._agent_mode,  # True=Agent(full), False=Ask(read-only)
            'use_think': self.think_check.isChecked(),
            'context_limit': self._get_current_context_limit(),
            'scene_context': self._collect_scene_context(),
            'supports_vision': self._current_model_supports_vision(),
            'plan_mode': self._plan_mode,
            'confirm_mode': bool(getattr(self, '_confirm_mode', False)),
        }
        if agent_params_overrides:
            agent_params.update(agent_params_overrides)
        # Only an explicit choice in this panel can authorize an unattended run.
        # Never accept an approval setting from a plan, retry, tool or restored history.
        yolo = (getattr(self, '_yolo_mode', False) is True
                and bool(agent_params['use_agent'] or agent_params['plan_mode']))
        if getattr(self, '_harness_state', None) is not None:
            self._harness_state.yolo_mode = yolo
        agent_params['confirm_mode'] = bool(getattr(self, '_confirm_mode', False))
        # A plan handoff or retry cannot override the current user's privacy setting.
        agent_params['auto_visual_review'] = is_auto_visual_review_enabled(getattr(self, '_user_paths', None))
        current_user_message = (
            user_message if user_message is not None else self._latest_user_message()
        )
        if agent_params['plan_mode'] and not agent_params.get('execution_context'):
            intent = task_intent(current_user_message)
            if may_draft(intent, None):
                current_plan = self._get_plan_manager().load_plan(self._session_id)
                agent_params['initial_plan'] = current_plan
                if may_draft(intent, current_plan):
                    self._plan_phase = 'planning'
                else:
                    self._show_toast(tr('scene.existing'))
        self._current_user_message = current_user_message
        agent_params['user_message'] = current_user_message
        from ..utils.fx_direction import production_brief
        session_data = getattr(self, '_sessions', {}).get(getattr(self, '_session_id', None), {})
        current = (current_user_message or '').strip()
        agent_params['routing_anchor'] = _routing_anchor(self, current)
        agent_params['manual_directive'] = self._build_manual_mode_directive(confirm_mode=agent_params['confirm_mode'])
        brief, fx_message = production_brief(session_data.get('fx_brief'), current_user_message)
        session_data['fx_brief'] = brief
        agent_params.update(fx_message=fx_message, fx_brief=brief)
        # Freeze the resolved value before entering the worker. Never read Qt from the loop.
        if hasattr(self, 'effort_combo'):
            from ..utils.reasoning_effort import resolve, has_user_image
            choice = self.effort_combo.currentData()
            effort = resolve(
                agent_params['provider'], agent_params['model'], choice, current_user_message,
                images=has_user_image(self._conversation_history),
                plan=bool(agent_params['plan_mode'] or agent_params.get('execution_context')),
            )
            agent_params['reasoning_effort'] = effort
            if effort and choice == 'auto':
                self._display_run_effort((agent_params['provider'], agent_params['model'], effort))
        from .run_recovery import RunProgress
        self._run_progress = RunProgress(
            not (agent_params['use_agent'] or agent_params['plan_mode'] or agent_params.get('execution_context')),
            agent_params.get('quick_selection'))

        self._save_model_preference()

        thread = threading.Thread(target=self._run_agent, args=(agent_params,), daemon=True)
        thread.start()

    # ===== 事件处理 =====
    
    def _on_send(self, *, text_only=False):
        text = self.input_edit.toPlainText().strip()
        if text and pause_pending(self, text):
            self.input_edit.clear()
            return
        # 任意 session 有 agent 在跑就阻止发送（AIClient 是共享的，不支持并行）
        if not text or run_admission_closed(self):
            return

        parsed_command = self._parse_slash_command(text)
        if parsed_command:
            command, args = parsed_command
            if getattr(self, f'_slash_{command}', None):
                self.input_edit.clear()
                self._execute_slash_command(command, args)
                return

        provider = self._current_provider()
        if not self.client.has_api_key(provider):
            self._on_set_key()
            return

        if getattr(self, "_fx_video_pending", False):
            self._show_toast("参考视频正在抽帧，请完成后再发送")
            return
        has_images = bool(self._pending_images) and not text_only
        if has_images and not self._current_model_supports_vision():
            self._refresh_image_warning()
            return

        # Complete the payload before consuming the draft or firing session hooks.
        processed_text = self._process_urls_in_text(text)
        msg_content, pending_imgs = processed_text, []
        if has_images:
            try:
                if len(self._pending_images) > 1:
                    self._rebudget_pending_images()
                pending_imgs = list(self._pending_images)
                msg_content = self._build_multimodal_content(processed_text, pending_imgs)
                if sum(part.get('type') == 'image_url' for part in msg_content) != len(pending_imgs):
                    raise ValueError(tr('image.incomplete'))
            except Exception as exc:
                self._show_toast(tr('image.failed') + ' · ' + str(exc))
                return

        session = getattr(self, '_sessions', {}).get(self._session_id, {})
        session.pop('quick_turn', None)
        if session.get('writes_paused') and new_user_goal(text):
            session.pop('writes_paused', None)
        self._fire_session_hook('on_session_start', self._session_id)
        self._add_user_message(text, images=pending_imgs)
        entry = {'role': 'user', 'content': msg_content}
        self._conversation_history.append(entry)
        session['retry_turn'] = (entry, text)
        self.input_edit.clear()
        if has_images:
            self._clear_pending_images()
        self._auto_rename_tab(text)
        self._start_agent_run(user_message=text)

    def _latest_user_message(self) -> str:
        """Return the latest user text without depending on mutable state later in the worker."""
        message = _last_submission(getattr(self, "_conversation_history", ()))
        if message is not None:
            content = message.get('content', '')
            quick = getattr(self, '_sessions', {}).get(getattr(self, '_session_id', None), {}).get('quick_turn')
            if quick and len(quick) == 4 and message is quick[0] and content == quick[2]:
                return quick[3]
            if isinstance(content, list):
                return ' '.join(
                    part.get('text', '')
                    for part in content
                    if part.get('type') == 'text'
                )
            return str(content or '')
        return ''

    def _retry_last_request(self):
        if run_admission_closed(self):
            return
        history = self._conversation_history
        user_message = self._latest_user_message()
        if not user_message:
            return
        sessions = getattr(self, '_sessions', {})
        sid = getattr(self, '_session_id', None)
        state = sessions.get(sid, {})
        if state.get('recovery'):
            from .run_recovery import review
            return review(self)
        if pending_paused(self):
            self._show_toast("待办已暂停，请重新说明需要执行的操作。")
            return
        if sid in sessions:
            retry = state.get('retry_turn')
            if not retry or retry[0] is not _last_submission(history):
                self._show_toast("无法确认本轮尚未写入，请先核对结果或计划，再明确下一步。")
                return
            user_message = retry[1]
        quick = state.get('quick_turn')
        options = None
        if quick and (quick[3] if len(quick) == 4 else quick[0].get('content')) == user_message:
            from .scene_actions import same_targets
            options = quick[1]
            if options.get('quick_selection') and not same_targets(options['quick_selection']):
                self._show_toast(tr('scene.changed'))
                return
            if options['plan_mode']:
                plan = self._get_plan_manager().load_plan(self._session_id)
                if plan and plan.get('status') not in ('completed', 'rejected'):
                    self._show_toast(tr('scene.existing'))
                    return
        if history and history[-1].get('role') == 'assistant':
            content = str(history[-1].get('content') or '')
            if content.startswith('[Error] '):
                history.pop()
        if options:
            self._start_agent_run(options, inject_scene=False, user_message=user_message)
        else:
            self._start_agent_run(user_message=user_message)

    def _select_agent_tools_for_message(
        self, user_message: str, use_web: bool = True, remember: bool = False, mode: str = 'agent',
        prior_task: str = None,
    ) -> List[dict]:
        """Prewarm relevant tools; discovery supplies missing capabilities per run."""
        try:
            from ..utils.tool_registry import get_tool_registry
            reg = get_tool_registry()
            history = (self._agent_history if getattr(self, '_agent_session_id', None)
                       else getattr(self, '_conversation_history', []))
            context, negative, positive = _selection_context(user_message or "", history, prior_task)
            selected = reg.select_tools_for_request(context, mode=mode)
            limits = _selection_limits((user_message or "").split('\nFX context ', 1)[0], prior_task)
            selected = _scope_selection(reg, selected, mode, positive, negative, limits)
            if any(t['function']['name'] == 'remember_memory' for t in selected):
                from ..utils.explicit_memory import ExplicitMemoryService
                if not ExplicitMemoryService.has_explicit_save_intent(user_message):
                    selected = [t for t in selected if t['function']['name'] != 'remember_memory']
        except Exception as e:
            raise RuntimeError("Tool selection unavailable; refusing unfiltered exposure") from e

        if not use_web:
            selected = [
                t for t in selected
                if t.get('function', {}).get('name') not in ('web_search', 'fetch_webpage')
            ]

        self._last_selected_tool_names = [
            tool.get('function', {}).get('name', '')
            for tool in selected
            if tool.get('function', {}).get('name')
        ]
        return UltraOptimizer.optimize_tool_definitions(selected)

    def _agent_run_limits(self) -> dict:
        """单次运行上限，可在用户 ai 配置中用 agent_max_iterations / agent_max_tool_calls 覆盖。"""
        limits = {
            'max_iterations': DEFAULT_AGENT_MAX_ITERATIONS,
            'max_tool_calls': DEFAULT_AGENT_MAX_TOOL_CALLS,
        }
        try:
            from shared.common_utils import load_user_config
            cfg, _ = load_user_config(getattr(self, '_username', ''), 'ai', dcc_type='houdini')
        except Exception as e:
            print(f"[Agent Limits] 读取配置失败，使用默认上限: {e}")
            return limits
        for key in limits:
            raw = (cfg or {}).get(f'agent_{key}')
            if raw is None:
                continue
            try:
                value = int(raw)
            except (TypeError, ValueError):
                print(f"[Agent Limits] agent_{key}={raw!r} 不是整数，忽略")
                continue
            if value > 0:
                limits[key] = value
        return limits

    def _run_agent(self, agent_params: dict):
        """后台运行 Agent
        
        Args:
            agent_params: 从主线程获取的参数（避免在后台线程访问 Qt 控件）
                - provider: AI 提供商
                - model: 模型名称
                - use_web: 是否启用网页搜索
                - use_agent: 是否启用 Agent 模式
                - use_think: 是否启用思考模式
                - context_limit: 上下文限制
        """
        # ⚠️ 从参数获取值，不直接访问 Qt 控件（线程安全）
        provider = agent_params['provider']
        model = agent_params['model']
        use_web = agent_params['use_web']
        use_agent = agent_params['use_agent']
        use_think = agent_params.get('use_think', True)
        context_limit = agent_params['context_limit']
        scene_context = agent_params.get('scene_context', {})
        supports_vision = agent_params.get('supports_vision', True)
        plan_mode = agent_params.get('plan_mode', False)
        execution_context = agent_params.get('execution_context') or {}
        confirmed_plan_execution = execution_context.get('type') == 'confirmed_plan'
        confirm_mode = agent_params.get('confirm_mode', True)
        yolo = getattr(self._harness_state, 'yolo_mode', False) is True
        session = self._run_session
        session_id = session.session_id
        history = session.conversation_history
        run = self._harness_state
        terminal_events = self._pending_terminal_events
        user_last_msg = str(agent_params.get('user_message') or '')
        intent = task_intent(user_last_msg)
        plan = execution_context.get('plan_data') or {}
        # Only the exact plan returned by this tab's successful card confirmation
        # can cross the handoff. Copies from tools, retries or history cannot.
        approved = (confirmed_plan_execution and plan is getattr(self, '_plan_handoff', None)
                    and plan.get('session_id') == session_id and plan.get('status') == 'confirmed')
        self._plan_handoff = None
        immediate = new_user_goal(user_last_msg, intent=intent)
        needs_card = (intent in {"confirm_plan", "approve_plan"} or bool(plan.get('approval'))
                      or (plan_mode and not immediate))
        run.plan_approval_pending = not approved and (needs_card or (confirmed_plan_execution and bool(plan)))
        stopped = intent in READ_ONLY_INTENTS or getattr(run, "writes_paused", False) is True
        paused = pending_paused(self, plan=confirmed_plan_execution) or stopped or run.plan_approval_pending
        plan_limits = restrictions(user_last_msg, intent=intent) if plan_mode or confirmed_plan_execution else frozenset()
        if plan_mode and not confirmed_plan_execution:
            current = agent_params.get('initial_plan')
            if 'initial_plan' not in agent_params and intent == "replace_plan":
                current = self._get_plan_manager().load_plan(session_id)
            if may_draft(intent, current):
                run.plan_request = (_last_submission(history), current)
            else:
                plan_limits |= {"create_plan", "*"}
        if paused or plan_limits or needs_card or not immediate:
            run.yolo_mode = yolo = False
        if "create_plan" in plan_limits or (confirmed_plan_execution and "*" in plan_limits):
            # An explicit refusal overrides the planning shortcut, including its
            # mandatory draft tool. Keep the request available for read-only help.
            use_agent = plan_mode = confirmed_plan_execution = False
            execution_context = {}
            agent_params = dict(agent_params, use_agent=False, plan_mode=False, execution_context={})
        
        # ★ 保存 agent_params 供反思钩子使用
        self._last_agent_params = agent_params
        
        # ★ 存储 Think 开关状态，供 ThinkingStreamParser 事件分发 / _on_thinking_chunk 使用
        self._think_enabled = use_think
        run_outcome = 'failed'
        payload = None
        try:
            if self._append_session_diagnostics_records([{
                'event_type': 'run_start', 'run_id': run.run_id, 'yolo_mode': yolo,
                'fx_build': '2026.12.25-p31', 'confirm_mode': confirm_mode,
                'execution_policy': 'yolo' if yolo else ('confirm' if confirm_mode else 'no_step'),
            }], session_id=session_id) is False:
                run.audit_state['degraded'] = True
            # ========================================
            # 🔥 Cache 优化：保持消息前缀稳定
            # ========================================
            # 消息结构：[系统提示] + [历史消息] + [上下文提醒+当前请求]
            # 前缀（系统提示+历史消息）保持稳定，提升 cache 命中率
            
            # 1. 系统提示词（根据思考模式和轮次选择版本）
            # 原生推理模型（Anthropic thinking / DeepSeek V4 / GLM-4.7 / o1-o4）不再注入 <think> XML 引导样板
            from houdini_agent.utils.provider_normalization import uses_native_thinking as _uses_native_thinking
            _use_xml_think = bool(use_think) and not _uses_native_thinking(provider, model, use_think)
            # 对话已有历史（续接轮）→ 用核心规则子集，节省 ~2000 tokens/轮，提升 cache 命中率
            # 首轮（无历史或全是 system 消息）→ 用完整规则，确保 AI 掌握所有约束
            _has_prior_history = has_prior_completed_turn(history)
            if _has_prior_history:
                sys_prompt = (
                    self._cached_prompt_core_think
                    if _use_xml_think else self._cached_prompt_core_no_think
                )
            else:
                sys_prompt = self._cached_prompt_think if _use_xml_think else self._cached_prompt_no_think

            # ★ Ask 模式：追加只读约束
            if not use_agent and not plan_mode:
                sys_prompt = sys_prompt + tr('ai.ask_mode_prompt')
                if "create_plan" in plan_limits:
                    sys_prompt += '\nDo not draft, save, or run a plan. Clarify the request if necessary.'
            
            # ★ Plan 规划保持独立模式；确认后由 Agent 携带 Plan 执行上下文。
            if confirmed_plan_execution:
                sys_prompt += tr('ai.yolo_execution_prompt' if yolo else 'ai.plan_mode_execution_prompt')
            elif plan_mode:
                sys_prompt += tr('ai.yolo_planning_prompt' if yolo else 'ai.plan_mode_planning_prompt')
            
            # ★ Agent 模式：追加复杂任务建议切换 Plan 的提示
            if yolo:
                sys_prompt += tr('ai.yolo_prompt')
            elif use_agent and not plan_mode and not confirmed_plan_execution:
                sys_prompt = sys_prompt + tr('ai.agent_suggest_plan_prompt')
                # ★ 直接执行模式：抑制模型主动逐步征询确认，一次性完成整条流程
                if run.plan_approval_pending or (not immediate and not approved):
                    sys_prompt += '\nWait for explicit user approval. Read-only checks are allowed. Do not perform edits.'
                elif not confirm_mode:
                    sys_prompt = sys_prompt + tr('ai.direct_execute_prompt')
            
            # ★ 个性注入：将成长系统形成的个性特征追加到 system prompt 末尾
            personality_text = self._get_personality_injection()
            if personality_text:
                sys_prompt = sys_prompt + "\n\n" + personality_text
            
            # ★ L0 核心记忆加载：用户手动 /remember 写入，优先级高于自动记忆（上限 8 条，按 confidence TopK）
            if self._memory_initialized and self._memory_store:
                try:
                    core_mems = self._memory_store.get_core_memories(max_count=8, username=self._username)
                    if core_mems:
                        core_lines = [f"- {m.rule}" for m in core_mems]
                        sys_prompt = sys_prompt + (
                            "\n\n[Core Memory — 以下为用户手动设定的核心记忆，优先级高于自动积累的经验，请务必优先遵守]\n"
                            + "\n".join(core_lines)
                        )
                except Exception as e:
                    print(f"[Memory] L0 核心记忆加载失败: {e}")
            
            # ★ 用户自定义规则注入（类似 Cursor Rules）
            rules_text = self._get_user_rules_injection()
            if rules_text:
                sys_prompt = sys_prompt + "\n\n" + rules_text
            
            # ★ Houdini 更新模式硬约束注入（放在 system prompt 末尾，AI 无法忽略）
            # 只在用户/hip 自身处于 Manual 时注入——此时 _pre_agent_update_mode 记录的是
            # 用户原始模式（Agent 尚未切换或已恢复），若它就是 Manual 说明这是用户的持久设置。
            manual_directive = agent_params.get('manual_directive')
            if manual_directive:
                sys_prompt = sys_prompt + "\n\n" + manual_directive
            
            execution_mode = 'plan_executing' if confirmed_plan_execution else (
                'plan_planning' if plan_mode else ('agent' if use_agent else 'ask')
            )
            auto_visual_review = agent_params.get('auto_visual_review') is True
            if stopped or (paused and execution_mode != 'plan_planning'):
                # Discovery, dispatch and automatic resume must see the same mode.
                self._last_agent_params = dict(agent_params, use_agent=False, plan_mode=False, execution_context={})
                execution_mode = 'ask'
                confirmed_plan_execution = plan_mode = auto_visual_review = False
                sys_prompt += '\n待办已暂停。仅回答当前只读问题。不得继续旧任务或回滚场景，歧义时先澄清。'
            capture_permission = capture_permission_for_request(auto_visual_review, user_last_msg, execution_mode)
            if not capture_permission.allowed_tools:
                capture_rule = 'Do not capture any images this turn, including via other tools.'
            else:
                allowed = ', '.join(sorted(capture_permission.allowed_tools))
                capture_rule = (f'Permitted capture tools this turn: {allowed}. '
                                'Do not capture other panels or use other tools for capture. ')
                if capture_permission.auto_gate:
                    capture_rule += 'Let the host schedule review at completion; do not capture each intermediate step.'
                else:
                    capture_rule += 'Only take the screenshot explicitly requested this turn.'
            setting = 'on' if auto_visual_review else 'off'
            gate = 'on' if capture_permission.auto_gate else 'off'
            sys_prompt += (f'\n\n[Run settings] Mode: {execution_mode}. Personal automatic visual review setting: {setting}. '
                           f'Automatic visual review this turn: {gate}. {capture_rule}')
            prior_task = ''
            inherited = {"*"} if paused else set()
            continuation = not confirmed_plan_execution and _is_followup(user_last_msg.strip())
            change = _target_change(user_last_msg)
            prefix = _RETARGET.match(user_last_msg.strip()) if not change and '/' in user_last_msg else None
            if (prefix and (prefix['role'] or prefix['correction'] or prefix['old']
                            or prefix['verb'] not in ('用', '是'))
                    and len(_NODE_PATH.findall(user_last_msg)) > 1):
                continuation = True
                inherited.add("*")
                sys_prompt += '\n目标不唯一。先向用户澄清，本轮禁止执行操作。'
            elif continuation:
                anchor = agent_params.get('routing_anchor')
                if anchor is not None:
                    prior_task = _previous_task(history, anchor, user_last_msg, inherited)
                if not prior_task:
                    inherited.add("*")
                    sys_prompt += '\n指代缺少本场景的明确任务。先向用户澄清，本轮禁止执行操作。'
                else:
                    sys_prompt += '\n续接意图不代表授权。涉及高风险操作必须重新明确确认。'
            discovery_limits = frozenset(inherited) | _selection_limits(user_last_msg, prior_task)
            if not (immediate or approved):
                # Bound references may route schemas, never authorize dispatch.
                inherited.add("*")
                if not prior_task and not _WIRE.search(user_last_msg):
                    discovery_limits |= {"*"}
            if change:
                # Only tools relevant to the bound task may be suggested. A
                # corrected reference alone does not authorize any write.
                inherited.add("*")
                sys_prompt += '\n本轮只更正目标。可核对节点，写入前须请用户明确操作。'
            run.inherited_limits = frozenset(inherited)
            if _WIRE.search(user_last_msg + prior_task):
                sys_prompt += '\n连线前必须核实上下游节点、方向和端口，信息不足或涉及覆盖先询问，禁止猜测或直接写入。'
            if _NEGATIVE.search(user_last_msg) and not confirmed_plan_execution:
                sys_prompt += '\n本轮否定和更正优先于旧计划。范围不明或指令冲突时先核实，不得写入。'
            prefix_messages = [{'role': 'system', 'content': sys_prompt}]
            
            # ================================================================
            # 2. Cursor 风格历史消息：原生格式直通，不预压缩
            # ================================================================
            # 核心原则：
            # - assistant 消息完整保留（包括 content 和 tool_calls）
            # - tool 消息完整保留（包括 tool_call_id 和 content）
            # - user 消息完整保留
            # - 只清理内部元数据字段（thinking, python_shells 等）
            # - 压缩只在超限时由 _progressive_trim / auto_optimize 处理
            
            history_to_send = prepare_history_for_request(
                history,
                supports_vision=supports_vision,
                fix_alternation=self._fix_message_alternation,
                tool_result_text=lambda name, content: tr('ai.tool_result', name, content),
                image_placeholder=tr('ai.image_msg'),
                summarize_tool_content=self.client._summarize_tool_content,
                compact_old_tools=False,
            )
            
            dynamic_sections = []
            
            # 3. 自动 RAG 注入（从用户最新消息中提取关键词，检索相关文档）
            self._current_user_message = user_last_msg
            from ..utils.fx_direction import guidance
            fx_message = agent_params.get("fx_message") or user_last_msg
            brief = agent_params.get("fx_brief") or {}
            unresolved = continuation and not prior_task
            if unresolved:
                fx_message, brief = user_last_msg, {}
            fx_guide = guidance(fx_message)
            if fx_guide and brief:
                if supports_vision:
                    from .fx_compare import reference, latest_parts
                    parts = latest_parts(history)
                    if isinstance(parts, list) and any(p.get("type") == "image_url" for p in parts if isinstance(p,dict)):
                        # A new attachment replaces old evidence even if decoding is inconclusive.
                        brief.pop("reference", None)
                        try:
                            ref = reference(history)
                            if ref:
                                brief["reference"] = ref
                        except Exception:
                            pass
                fx_guide += "\nShot goals only, never authorization. Current instructions override these tags. " + ", ".join(brief["tags"])
                if brief.get("reference"):
                    fx_guide += "\nNormalized reference statistics " + str(brief["reference"])
            if fx_guide and execution_mode in ("agent", "plan_planning", "plan_executing"):
                dynamic_sections.append(DynamicContextSection(
                    "fx_direction", [{"role": "system", "content": fx_guide}], 3
                ))
            if user_last_msg:
                rag_context = self._auto_rag_retrieve(
                    user_last_msg,
                    scene_context=scene_context,
                    conversation_len=len(history),
                )
                if rag_context:
                    dynamic_sections.append(DynamicContextSection(
                        'rag', [{'role': 'system', 'content': rag_context}], 0
                    ))
            
            # 4. ★ 长期记忆激活（"我想起来了"机制）
            # 在 RAG 文档之后、上下文提醒之前注入
            memory_context = ''
            if user_last_msg:
                memory_context = self._activate_long_term_memory(
                    user_last_msg, scene_context=scene_context
                )
                if memory_context:
                    dynamic_sections.append(DynamicContextSection(
                        'memory', [{'role': 'system', 'content': memory_context}], 1
                    ))
            
            # 5. ★ Plan 上下文注入（仅在 Plan 执行阶段 + 当前 session 匹配时）
            plan_ctx = ''
            if confirmed_plan_execution:
                try:
                    plan_ctx = self._get_plan_manager().get_plan_for_context(session_id)
                    if plan_ctx:
                        dynamic_sections.append(DynamicContextSection(
                            'plan', [{'role': 'system', 'content': plan_ctx}], 2
                        ))
                except Exception as e:
                    print(f"[Plan] Context injection error: {e}")
            
            # 6. 上下文提醒（放在最后，不破坏 cache 前缀）
            # ⚠️ Cache 优化：动态内容放在末尾，保持前缀稳定
            context_reminder = '' if paused else self._get_context_reminder()
            if context_reminder:
                dynamic_sections.append(DynamicContextSection(
                    'context_reminder',
                    [{'role': 'system', 'content': f"[Context] {context_reminder}"}],
                    3,
                ))

            context_assembly = build_context(
                prefix_messages=prefix_messages,
                history_messages=history_to_send,
                dynamic_sections=dynamic_sections,
            )
            if session.context_summary:
                context_assembly.summary_message = {
                    'role': 'system',
                    'content': session.context_summary,
                }
            
            # 工具必须先选定，messages 与实际 tools 才能共同参与预算。
            from ..utils.tool_registry import get_tool_registry
            exposure_mode = 'ask' if unresolved and execution_mode == 'agent' else execution_mode
            tools = self._select_agent_tools_for_message(
                fx_message, use_web=use_web, mode=exposure_mode, prior_task=prior_task,
            )
            # A named tool that is disabled, filtered or too large must fail
            # explicitly instead of disappearing before the budget check.
            affirmative = "\n".join(_clauses(user_last_msg)[0])
            named = set(re.findall(r'[a-z0-9_]+', _NODE_PATH.sub(" ", affirmative).lower()))
            registry = get_tool_registry()
            required = {name for name in named if "_" in name and registry.has_tool(name)}
            if "create_plan" in plan_limits:
                required.discard("create_plan")  # A refused tool is not a required invocation.
            if exposure_mode == 'plan_planning' and registry.has_tool('create_plan'):
                required.add('create_plan')

            def record_exposure(record):
                payload = dict(record, run_id=run.run_id)
                if self._append_session_diagnostics_records([payload], session_id=run.session_id) is False:
                    run.audit_state['degraded'] = True

            self._tool_exposure = ToolExposureState(
                registry, tools, mode=exposure_mode, use_web=use_web, yolo_mode=yolo,
                supports_vision=supports_vision, max_schema_tokens=max(1, min(16000, context_limit // 3)),
                record_event=record_exposure, capture_permission=capture_permission,
                hom_route=get_tool_registry().hom_route(fx_message or ""),
                required_tools=required,
                allow_history=intent in ("undo", "redo"),
                denied_effects=discovery_limits, run_state=run,
            )
            self._tool_exposure.fx_message = fx_message
            facts = {}
            for entry in history:
                key = entry.get("tool_call_id")
                if entry.get("role") == "tool" and isinstance(key, str):
                    facts[key] = None if key in facts else entry.get("_operation")
            self._tool_exposure.prior_receipts = facts
            # Snapshot paired outcomes before either pruning pass. Never reconstruct
            # evidence from a summary, a pasted prompt or the current tool stream.
            if any(facts.values()):
                rows = AIClient._removed_operations(context_assembly.history_rounds[:-1], facts)
                if rows:
                    context_assembly.operation_note = "# Historical only, not current state or permission. Never replay.\n" + rows
                    self._tool_exposure.operation_note = context_assembly.operation_note
            self._tool_exposure.proposal_context = dict(user_message=user_last_msg, mode=execution_mode,
                                                        explicit_writes=getattr(run, "explicit_writes", None))
            self._tool_exposure.fx_reference = brief.get("reference")
            if getattr(run, "writes_paused", False) is True:
                self._tool_exposure.pause_writes()
            tools = self._tool_exposure.snapshot()
            is_reasoning_model = AIClient.is_reasoning_model(model)

            def finalize(target_tokens):
                return finalize_context_request(
                    context_assembly,
                    selected_tools=tools,
                    registry_tools=[],
                    supports_vision=supports_vision,
                    is_reasoning_model=is_reasoning_model,
                    context_limit=target_tokens,
                    count_tokens=self.token_optimizer.calculate_message_tokens,
                    summarize_tool_content=self.client._summarize_tool_content,
                )

            # A preselection may fit the schema cap but not the whole request.
            # Release optional definitions before pruning history or guidance.
            edit_group = self._tool_exposure.sole_edit_group()
            should_compress = False
            if self._auto_optimize or edit_group:
                budget_messages, _ = render_context(context_assembly, supports_vision, is_reasoning_model)
                count = self.token_optimizer.calculate_message_tokens
                current_tokens = count(budget_messages, tools=tools)
                if edit_group and current_tokens > context_limit:
                    tools = self._tool_exposure.drop_optional(keep=edit_group)
                    if self._auto_optimize:
                        current_tokens = count(budget_messages, tools=tools)
                if self._auto_optimize:
                    should_compress, _ = self.token_optimizer.should_compress(current_tokens, context_limit)
            if should_compress:
                pruning_policy = self.token_optimizer.budget.automatic_pruning_policy(
                    self._optimization_strategy
                )
                optimized = finalize(int(context_limit * pruning_policy.target_ratio))
                saved = current_tokens - optimized.budget_result.final_tokens
                if saved > 0:
                    self._addStatus.emit(tr('opt.auto_status', saved))
            
            # ⚠️ 使用从主线程传入的参数（不直接访问 Qt 控件）
            # provider, model, use_web, use_agent 已在方法开头从 agent_params 获取
            
            # 调试：显示正在请求
            self._addStatus.emit(f"Requesting {provider}/{model}...")
            
            request = finalize(context_limit)
            within_budget = request.budget_result.within_budget
            if not within_budget or 'memory' not in request.retained_dynamic_sections:
                self._pending_memory_reinforcement = None
            if not within_budget:
                raise RuntimeError(
                    "Context cannot fit the provider budget without truncating message text or breaking a tool chain "
                    f"({request.budget_result.final_tokens}/{request.budget_result.target_tokens} tokens)."
                )
            
            # ★ Plan 模式的静默工具集合（不在 UI 中显示的工具）
            _silent = self._SILENT_TOOLS | self._PLAN_SILENT_TOOLS if (plan_mode or confirmed_plan_execution) else self._SILENT_TOOLS
            
            # ★ 通用回调：每轮 API 迭代开始时显示 "Generating..." 状态
            # 第1轮也显示，填补 Send → 首字之间的空白
            attempt = getattr(self, '_stream_attempt', None)

            def _on_iter(i: int) -> None:
                if attempt:
                    attempt(False)
                self._showGenerating.emit()
                if self._harness_state:
                    self._harness_state.iteration = i
            
            # 准备跨轮真实上下文锚点、活跃 Plan/Todo 保活文本与压缩回调
            _initial_actual_tokens = int((session.context_anchor or {}).get('tokens') or 0)
            _state_context = "\n\n".join(text for text in (plan_ctx, context_reminder) if text)

            def _on_compacted(meta):
                if isinstance(meta, dict):
                    b_tok = int(meta.get('before_tokens') or 0)
                    a_tok = int(meta.get('after_tokens') or 0)
                    self._addStatus.emit(f"🗜️ 上下文已自动压缩: ~{b_tok} → ~{a_tok} tokens")

            progress = getattr(self, '_run_progress', None)
            from .task_evidence import TaskEvidence
            confirmed = execution_context.get('plan_data') or {}
            evidence = TaskEvidence(confirmed.get('acceptance_checks', []) if confirmed_plan_execution else [])
            if progress is not None:
                progress.evidence = evidence

            def live_context():
                # Snapshot at compaction, not at the beginning of the turn.
                current = _state_context
                if confirmed_plan_execution:
                    live = self._get_plan_manager().get_plan_for_context(session_id)
                    if live:
                        current = '\n'.join((live, context_reminder or ''))
                return current + '\n' + evidence.compaction_state()

            delivery = None
            if fx_guide and execution_mode in ("agent", "plan_executing"):
                from .fx_delivery import Delivery

                def save_version(name, args):
                    if self.client.is_stop_requested() or self._harness_state is not run:
                        return {"success": False, "error": "任务已停止"}
                    receipt = self._execute_tool_with_policy(name, args)
                    if receipt.get("success"):
                        self._addStatus.emit("FX 独立版本 " + str((receipt.get("data") or {}).get("path", "")))
                    return receipt

                delivery = Delivery(user_last_msg, yolo, save_version, self._tool_exposure.record_fx_review)

            def on_tool_call(name, arguments):
                if progress is not None:
                    progress.started(name)
                if (self._harness_state is not run or getattr(self, '_ai_tab_active', True) is False
                        or name in _silent or ((plan_mode or confirmed_plan_execution) and name == 'create_plan')):
                    return
                self._toolResultReady.emit(name, "", run.run_id)
                self._showToolStatus.emit(name)

            def on_tool_result(name, arguments, result):
                if progress is not None:
                    progress.finished(result)
                if delivery is not None:
                    delivery.observe(name, arguments, result)
                if name not in _silent and self._harness_state is run and getattr(self, '_ai_tab_active', True) is not False:
                    self._add_tool_result(name, result, arguments)
                    self._hideToolStatus.emit()

            plan_resume = None
            if confirmed_plan_execution:
                self._init_plan_resume_state()
                plan_resume = self._check_plan_resume
            from ..utils.of3d_usage import task
            with task(execution_mode):
                result = execute_agent_request(
                    self.client, request, mode=execution_mode, model=model, provider=provider,
                    enable_thinking=use_think, supports_vision=supports_vision, context_limit=context_limit,
                    reasoning_effort=agent_params.get('reasoning_effort'),
                    auto_visual_review=auto_visual_review, user_message=user_last_msg, evidence=evidence,
                    tool_exposure=self._tool_exposure, plan_resume=plan_resume,
                    run_limits=self._agent_run_limits() if execution_mode in ('agent', 'plan_executing') else {},
                    initial_actual_tokens=_initial_actual_tokens, state_context=live_context,
                    events=ExecutionEvents(
                        generating=lambda: self._showGenerating.emit(), content=lambda text: self._on_content_with_limit(text),
                        thinking=lambda text: self._on_thinking_chunk(text), tool_call=on_tool_call,
                        tool_result=on_tool_result, delta=lambda name, delta, acc: self._toolArgsDelta.emit(session_id, name, delta, acc),
                        iteration=_on_iter, compacted=_on_compacted, attempt=attempt,
                    ),
                )
            
            stopped = self.client.is_stop_requested() or result.get('stopped')
            if result.get('ok') and not stopped:
                if delivery is not None:
                    result['fx_delivery'] = delivery.finish()
                if confirmed_plan_execution or (execution_mode == 'agent' and (evidence.writes or evidence.uncertain)):
                    # Finalize on the owner thread only after restoring the update mode.
                    result['_pending_acceptance'] = (evidence, confirmed if confirmed_plan_execution else None)
                run_outcome = 'completed'
                payload = result
            else:
                if stopped:
                    run_outcome = 'stopped'
                    # Stop can race the final successful stream return.
                    if result.get("tool_calls_history") and "write_status" not in result:
                        result = self.client._interrupted_run(
                            "用户停止了请求", result["tool_calls_history"], result.get("call_records", []),
                            result.get("iterations", 0), result.get("usage", {}), "", result.get("new_messages"),
                            stopped=True)
                    payload = result.get("error") if result.get("write_status") in ("executed", "unknown") else None
                else:
                    payload = f"API Error: {result.get('error', 'Unknown error')}"
                if result.get("new_messages") or result.get("write_status") in ("executed", "unknown"):
                    payload = dict(error=payload, new_messages=result.get("new_messages", []),
                                   write_status=result.get("write_status"))
                
        except Exception as e:
            import traceback
            if self.client.is_stop_requested():
                run_outcome = 'stopped'
            else:
                # 显示完整错误信息
                error_detail = f"{type(e).__name__}: {str(e)}"
                print(f"[AI Tab Error] {traceback.format_exc()}")  # 控制台输出
                payload = error_detail
        finally:
            try:
                recorded = self._append_session_diagnostics_records([{
                    'event_type': 'run_end', 'run_id': run.run_id, 'outcome': run_outcome,
                    'audit_status': 'degraded' if run.audit_state.get('degraded') else 'healthy',
                }], session_id=session_id)
                if recorded is False:
                    run.audit_state['degraded'] = True
            except Exception:
                run.audit_state['degraded'] = True
                logging.getLogger(__name__).exception('Unable to record run_end for %s', run.run_id)
            finally:
                if getattr(self, '_ai_tab_active', True) is not False:
                    terminal_events.put((run.run_id, run_outcome, payload))
                    try:
                        self._agentFinished.emit()
                    except RuntimeError:
                        # The GUI can destroy the receiver between the check and emit.
                        if is_qobject_alive(self):
                            raise
