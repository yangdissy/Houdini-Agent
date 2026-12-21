"""Local parameter edits. Call only on the Houdini UI thread."""

from copy import deepcopy
from math import isfinite, isclose
from types import MappingProxyType
from uuid import uuid4

from ..utils.undo_guard import plain_values


class Conflict(Exception):
    """The preview no longer describes an editable parameter."""


def available(tab):
    host = getattr(tab, '_houdini_main_thread_executor', None)
    return (getattr(tab, '_agent_session_id', None) is None
            and not getattr(tab, '_main_thread_busy', False)
            and not getattr(tab, '_host_recovery_required', False)
            and not (host and (host.is_blocked() or host.is_shutdown())))


def pending(tab):
    """Newest card per parameter. Never expose another tab's controls."""
    seen = set()
    for entry in reversed(getattr(tab, '_pending_ops', ())):
        label, kind, paths, snap = entry
        if (kind != 'modify' or label._decided or label._undo_owner != tab._session_id
                or not snap or not snap.get('new_raw') or not snap.get('old_raw')
                or paths != [snap.get('node_path')]):
            continue
        key = (paths[0], snap['param_name'])
        if key not in seen:
            seen.add(key)
            yield entry


def inspect_value(hou, snap):
    node = hou.node(snap['node_path'])
    if node is None or node.sessionId() != snap['session_id']:
        raise Conflict()
    multi = snap.get('is_tuple')
    name = snap['param_name']
    parm = node.parmTuple(name) if multi else node.parm(name)
    if parm is None:
        raise Conflict()
    parts = list(parm) if multi else [parm]
    if plain_values(parts) != snap['new_raw']:
        raise Conflict()
    current = list(parm.eval()) if multi else parm.eval()
    if current != snap['new_value']:
        raise Conflict()
    return parts


def candidate(hou, snap, step, original):
    """A quarter of the signed original change. Never scale past 2x or through zero."""
    if step not in range(1, 9):
        raise Conflict()
    parts = inspect_value(hou, snap)
    old, new = snap['old_value'], original
    if not snap.get('is_tuple'):
        old, new = [old], [new]
    if len(old) != len(parts) or len(new) != len(parts):
        raise Conflict()
    values = []
    for part, start, end in zip(parts, old, new):
        template = part.parmTemplate()
        if (template.type() != hou.parmTemplateType.Float or part.isLocked() or part.isDisabled()
                or type(start) not in (int, float) or type(end) not in (int, float)):
            raise Conflict()
        value = start + (end - start) * step / 4
        if (not isfinite(value) or (template.minIsStrict() and value < template.min())
                or (template.maxIsStrict() and value > template.max())):
            raise Conflict()
        values.append(value)
    return values if snap.get('is_tuple') else values[0]


class Versions:
    """A card retains its first undo target even as the displayed endpoint advances."""

    def __init__(self, entry):
        self.label, _, self.paths, self.snap = entry
        self.versions = [(4, dict(self.snap))]
        self.blocked = False

    def check(self, tab):
        if (self.blocked or not available(tab) or not tab._agent_mode or tab._plan_mode
                or not any(e[0] is self.label and e[3] is self.snap for e in pending(tab))):
            raise Conflict()

    def preview(self, tab, direction):
        import hou
        self.check(tab)
        step = self.versions[-1][0] + direction
        value = candidate(hou, self.snap, step, self.versions[0][1]['new_value'])
        if value == self.snap['new_value']:
            raise Conflict()
        return len(self.versions), step, value

    def _sync(self):
        latest = self.versions[-1][1]
        self.snap.update(new_raw=latest['new_raw'], new_value=latest['new_value'])
        self.label.update_param_diff(self.snap)

    def back(self, tab):
        self.check(tab)
        if len(self.versions) == 1:
            return tab._undo_operation_card(self.label, 'modify', self.paths, self.snap)
        if not tab._undo_node_operation('modify', self.paths, self.versions[-1][1]):
            return False
        self.versions.pop()
        self._sync()
        return True

    def apply(self, tab, preview):
        import hou
        from .harness_engine import GovernedToolExecutor
        _, step, value = preview
        direction = step - self.versions[-1][0]
        if direction not in (-1, 1) or self.preview(tab, direction) != preview:
            raise Conflict()
        owner = self.label._undo_owner
        name = 'set_node_parameter'
        args = dict(node_path=self.paths[0], param_name=self.snap['param_name'], value=value)

        def approved(tool, params):
            return tool == name and args == params and self.preview(tab, direction) == preview

        def write(tool, params, confirmed):
            if not approved(tool, params):
                raise Conflict()
            # MCP owns the undo group. Hooks may inspect but cannot retarget this preview.
            locked = dict(params)
            if isinstance(locked['value'], list):
                locked['value'] = tuple(locked['value'])
            return tab.mcp.execute_tool(tool, MappingProxyType(locked), mode='agent')

        executor = GovernedToolExecutor(
            tab._tool_policy_engine, write, confirm=approved, retry_limit=0,
            audit=lambda record: tab._append_session_diagnostics_records(
                [record], session_id=owner, strict=True))
        result = executor.execute(name, deepcopy(args), {
            'mode': 'agent', 'session_id': owner, 'run_id': uuid4().hex,
            'username': tab._username, 'confirm_mode': True,
            'agent_created_paths': frozenset(tab._session_agent_created_paths),
        })
        after = result.get('_undo_snapshot') or {}
        if (not result.get('success') or after.get('old_raw') != self.snap['new_raw']
                or after.get('old_value') != self.snap['new_value']
                or any(after.get(k) != self.snap.get(k)
                       for k in ('session_id', 'node_path', 'param_name', 'is_tuple'))):
            raise Conflict()
        inspect_value(hou, after)
        expected = value if isinstance(value, list) else [value]
        actual = after['new_value'] if after.get('is_tuple') else [after['new_value']]
        if len(actual) != len(expected) or not all(
                isclose(a, b, rel_tol=1e-6, abs_tol=1e-10) for a, b in zip(actual, expected)):
            raise Conflict()
        self.versions.append((step, after))
        self.blocked = result.get('audit_status') == 'degraded'
        self._sync()
        tab._refresh_node_context()
        return not self.blocked
