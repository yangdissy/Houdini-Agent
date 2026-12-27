"""Bounded interruption summary. No tool arguments, images, or automatic replay."""
import re
from dataclasses import dataclass, field

from .task_evidence import TaskEvidence


@dataclass
class RunProgress:
    read_only: bool
    selection: object = None
    calls: int = 0
    results: int = 0
    succeeded: int = 0
    recent: list = field(default_factory=list)
    partial: int = 0
    applied_paths: list = field(default_factory=list)
    failed_paths: list = field(default_factory=list)

    evidence: TaskEvidence = field(default_factory=TaskEvidence)

    restored: bool = False
    write_status: str = ""

    @property
    def unverified_write(self):
        return self.write_status in ("executed", "unknown")

    def checkpoint(self):
        def paths(values):
            return [p for p in values if isinstance(p, str) and len(p) <= 160
                    and re.fullmatch(r'(?:/[\w.-]+)+', p) and '..' not in p.split('/')][-8:]

        last = self.evidence.last_write or {}
        selection = self.selection if isinstance(self.selection, dict) else {}
        targets = [t[0] for t in selection.get('targets', []) if isinstance(t, (tuple, list)) and t]
        latest = [last.get('node_path')]
        if self.restored:
            latest, targets = self.recent[:1], self.recent[1:]
        return dict(version=1, calls=self.calls, results=self.results, succeeded=self.succeeded,
                    partial=self.partial, applied=paths(self.applied_paths), failed=paths(self.failed_paths),
                    last_target=paths(latest), previous_targets=paths(targets), write_status=self.write_status)

    @classmethod
    def from_checkpoint(cls, data):
        if not isinstance(data, dict) or data.get('version') != 1:
            return None
        counts = {key: data.get(key) for key in ('calls', 'results', 'succeeded', 'partial')}
        if (not all(type(v) is int and 0 <= v <= 100000 for v in counts.values())
                or counts['succeeded'] + counts['partial'] > counts['results']):
            return None
        obj = cls(False, restored=True, **counts)
        if data.get("write_status") in ("executed", "unknown", "not_started"):
            obj.write_status = data["write_status"]
        for key in ('applied', 'failed', 'last_target', 'previous_targets'):
            values = data.get(key, [])
            if not isinstance(values, list) or len(values) > 8 or any(
                    not isinstance(p, str) or len(p) > 160 or not re.fullmatch(r'(?:/[\w.-]+)+', p)
                    or '..' in p.split('/') for p in values):
                return None
        obj.applied_paths = list(data.get('applied', []))
        obj.failed_paths = list(data.get('failed', []))
        obj.recent = list(data.get('last_target', [])) + list(data.get('previous_targets', []))
        obj.evidence.uncertain = True
        return obj

    def started(self, name):
        self.calls += 1
        self.recent = (self.recent + [str(name)[:64]])[-4:]

    def finished(self, result):
        self.results += 1
        if isinstance(result, dict) and (result.get('partial') or result.get('thread_still_running')
                                         or result.get('scene_consistency') == 'unknown'):
            self.evidence.invalidate()
            self.evidence.uncertain = True
        if isinstance(result, dict) and result.get('partial'):
            self.partial += 1
            data = result.get('data') or {}
            paths = list((result.get('verification') or {}).get('created_paths') or [])
            paths.extend(item.get('path') for item in data.get('set', []))
            failed = [item.get('path') for item in data.get('failed', [])]
            for bucket, items in ((self.applied_paths, paths), (self.failed_paths, failed)):
                bucket.extend(p[:160] for p in items if isinstance(p, str) and p.startswith('/'))
                del bucket[:-8]
            return
        if isinstance(result, dict) and result.get('success') is True:
            self.succeeded += 1
            # Keep only paths already present in the UI's undo cards, never raw tool output.
            snap = result.get('_undo_snapshot')
            if self.recent and isinstance(snap, dict):
                paths = [snap.get('node_path')]
                nodes = snap.get('created_nodes')
                if isinstance(nodes, list):
                    paths.extend(n.get('path') for n in nodes[:3] if isinstance(n, dict))
                targets = [p[:160] for p in paths if isinstance(p, str) and p.startswith('/')]
                if targets:
                    self.recent = (self.recent + [', '.join(targets)])[-4:]

    def summary(self):
        from ..ui.i18n import tr
        unknown = max(self.calls, self.results) - self.succeeded - self.partial
        if self.partial:
            report = tr('tune.partial_report', self.succeeded, self.partial, unknown,
                      ', '.join(self.applied_paths) or '—', ', '.join(self.failed_paths) or '—')
        else:
            report = tr('tune.report', self.succeeded, unknown)
        last = self.evidence.last_read
        if last:
            report += ' ' + tr('ai.historical_read', last['node_path'], last['frame'], last['observed_at'])
        if self.restored:
            report += ' ' + tr('tune.restored_review', ', '.join(self.recent) or '—')
        return report


def pending_write(state):
    """A read-only follow-up cannot resolve an earlier interruption."""
    previous = state.get("recovery")
    if state.get("writes_paused") and isinstance(previous, RunProgress) and previous.unverified_write:
        return previous
    return None


def remember(tab):
    state = getattr(tab, '_sessions', {}).get(tab._agent_session_id)
    progress = getattr(tab, '_run_progress', None)
    if state is not None and isinstance(progress, RunProgress):
        if progress.unverified_write or not pending_write(state):
            state['recovery'] = progress


def review(tab):
    """Keep history intact and ask for a read-only assessment even in Agent mode."""
    from .runtime_state_mixin import run_admission_closed
    from .scene_actions import same_targets
    from ..ui.i18n import tr
    if run_admission_closed(tab) or getattr(tab, '_main_thread_busy', False):
        return
    state = tab._sessions[tab._session_id]
    progress = state.get('recovery')
    if progress is None:
        return
    options = dict(use_agent=False, plan_mode=False, use_web=False)
    if progress.selection:
        if not same_targets(progress.selection):
            tab._show_toast(tr('scene.changed'))
            return
        options['quick_selection'] = progress.selection
    if not tab.client.has_api_key(tab._current_provider()):
        tab._on_set_key()
        return
    text = tr('tune.retry_prompt') if progress.read_only else tr('tune.review_prompt', progress.summary())
    tab._fire_session_hook('on_session_start', tab._session_id)
    tab._add_user_message(text)
    entry = {'role': 'user', 'content': text}
    tab._conversation_history.append(entry)
    state['quick_turn'] = (entry, options)
    tab._start_agent_run(options, user_message=text, inject_scene=False)
