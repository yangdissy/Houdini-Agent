"""Small, serializable selection snapshots. No Qt, host callbacks or node handles."""
from dataclasses import dataclass
from typing import Tuple
import uuid


MAX_TARGETS = 12
_HOST = uuid.uuid4().hex


@dataclass(frozen=True)
class Target:
    path: str
    type_name: str
    identity: int


@dataclass(frozen=True)
class Selection:
    count: int
    targets: Tuple[Target, ...]

    @property
    def kind(self):
        if not self.count:
            return 'network'
        if self.count > 1:
            return 'multi'
        name = self.targets[0].type_name.lower()
        # Strip namespaces and version suffixes without matching user node names.
        parts = name.split('::')
        if any('wrangle' in part for part in parts):
            return 'vex'
        if any(part.startswith(('filecache', 'filecachecore', 'rop_geometry', 'dopio',
                                'georop', 'usd_rop', 'file', 'cache')) for part in parts):
            return 'cache'
        if any(part.startswith(('pyro', 'gas', 'smoke', 'volumerasterize')) for part in parts):
            return 'pyro'
        if any(part.startswith('pop') for part in parts):
            return 'pop'
        return 'node'

    def binding(self):
        return {'host': _HOST, 'count': self.count,
                'targets': [[n.path, n.type_name, n.identity] for n in self.targets]}

    def describe(self):
        return ', '.join('{} ({})'.format(n.path, n.type_name) for n in self.targets)


def _network(hou):
    if not hou.isUIAvailable():
        return None
    ui = hou.ui
    cursor = getattr(ui, 'paneTabUnderCursor', lambda: None)()
    if cursor and cursor.type() == hou.paneTabType.NetworkEditor:
        return cursor.pwd()
    # Multiple different visible networks are ambiguous when the mouse is in chat.
    visible = {}
    for pane in ui.paneTabs():
        if pane.type() == hou.paneTabType.NetworkEditor and pane.isCurrentTab():
            node = pane.pwd()
            if node:
                visible[node.path()] = node
    return next(iter(visible.values())) if len(visible) == 1 else None


def capture_selection(hou):
    """Main thread only. The idle poll reads identities, never parameters or geometry."""
    selected = hou.selectedNodes()
    nodes = selected[:MAX_TARGETS] if selected else (_network(hou),)
    if not nodes[0]:
        return None
    targets = tuple(Target(n.path(), n.type().name(), n.sessionId()) for n in nodes)
    return Selection(len(selected), targets)


def current_selection():
    try:
        import hou
        if getattr(hou.hipFile, 'isLoadingHipFile', lambda: False)() or getattr(hou.hipFile, 'isShuttingDown', lambda: False)():
            return None
        return capture_selection(hou)
    except Exception:
        # Missing host, deleted node or a pane being rebuilt. Never guess /obj.
        return None


def same_targets(binding):
    current = current_selection()
    return current is not None and current.count <= MAX_TARGETS and current.binding() == binding


def inspect_local(selection, hou, tr):
    """Explicit inspection only. No model, history, parameter evaluation or forced cook."""
    lines = []
    if not selection.count:
        target = selection.targets[0]
        parent = hou.node(target.path)
        if parent is None or parent.sessionId() != target.identity:
            raise ValueError('stale')
        nodes = parent.children()
        lines.append(tr('scene.children', target.path, len(nodes)))
        lines.extend('{} · {}'.format(n.name(), n.type().name()) for n in nodes[:MAX_TARGETS])
        count = len(nodes)
    else:
        count = selection.count
        for t in selection.targets:
            node = hou.node(t.path)
            if node is None or node.sessionId() != t.identity:
                raise ValueError('stale')
            lines.append('{} · {}'.format(t.path, t.type_name))
            try:
                errors = node.errors()
                warnings = node.warnings()
                lines.append(tr('scene.connections', len(node.inputConnections()), len(node.outputConnections()),
                                len(errors), len(warnings)))
                for issue in list(errors[:2]) + list(warnings[:1]):
                    lines.append(str(issue)[:320])
            except Exception:
                lines.append(tr('scene.no_status'))
            if selection.count == 1:
                names = {'vex': ('snippet',), 'cache': ('file', 'sopoutput', 'filemethod'),
                         'pyro': ('divsize', 'voxelsize', 'dissipation'),
                         'pop': ('constantrate', 'impulsecount', 'life')}.get(selection.kind, ())
                for name in names:
                    try:
                        parm = node.parm(name)
                        if parm is not None:
                            raw = parm.rawValue()
                            lines.append(name + ' = ' + raw[:420] + ('…' if len(raw) > 420 else ''))
                    except Exception:
                        continue
    if count > MAX_TARGETS:
        lines.append(tr('scene.more', count - MAX_TARGETS))
    return '\n'.join(lines)


def start_action(tab, selection, goal=None):
    """Submit an explicit Ask or Plan turn independently of the message draft."""
    from ..ui.i18n import tr
    from .runtime_state_mixin import run_admission_closed
    from .turn_constraints import may_draft, new_user_goal, pause_pending, task_intent
    if goal and pause_pending(tab, goal):
        return False
    if run_admission_closed(tab) or getattr(tab, '_main_thread_busy', False):
        return False
    if not selection or selection.count > MAX_TARGETS or selection != current_selection():
        tab._show_toast(tr('scene.changed'))
        return False
    intent = task_intent(goal)
    planning = may_draft(intent, None)
    if goal is not None:
        if not goal.strip():
            return False
        existing = tab._get_plan_manager().load_plan(tab._session_id)
        if existing and intent not in ("answer", "inspect", "query") and not may_draft(intent, existing):
            tab._show_toast(tr('scene.existing'))
            return False
    if not tab.client.has_api_key(tab._current_provider()):
        tab._on_set_key()
        return False
    task = (tr('scene.plan_prompt', goal.strip()) if planning else
            goal or tr('scene.ask_prompt', tr('scene.' + selection.kind + '.question')))
    text = tr('scene.target', selection.describe()) + '\n' + task
    options = {'use_agent': False, 'plan_mode': planning, 'use_web': False,
               'quick_selection': selection.binding()}
    tab._fire_session_hook('on_session_start', tab._session_id)
    tab._add_user_message(text)
    entry = {'role': 'user', 'content': text}
    tab._conversation_history.append(entry)
    tab._auto_rename_tab(text)
    # Retry must not become a write-capable Agent turn if the toolbar was on Agent.
    # The model needs the translated instructions and selected paths. Policy
    # needs only the user's own goal, also on retry and plan confirmation.
    source = goal.strip() if goal is not None else text
    tab._sessions[tab._session_id]['retry_turn'] = (entry, source)
    tab._sessions[tab._session_id]['quick_turn'] = (entry, options, text, source)
    if planning and new_user_goal(goal, intent=intent):
        tab._sessions[tab._session_id].pop("writes_paused", None)
    tab._start_agent_run(options, user_message=source, inject_scene=False)
    return True
