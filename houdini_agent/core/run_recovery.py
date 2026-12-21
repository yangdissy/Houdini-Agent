"""In-memory interruption summary. No tool arguments, images, or automatic replay."""
from dataclasses import dataclass, field


@dataclass
class RunProgress:
    read_only: bool
    selection: object = None
    calls: int = 0
    results: int = 0
    succeeded: int = 0
    recent: list = field(default_factory=list)

    def started(self, name):
        self.calls += 1
        self.recent = (self.recent + [str(name)[:64]])[-4:]

    def finished(self, result):
        self.results += 1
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
        return tr('tune.report', self.succeeded, max(self.calls, self.results) - self.succeeded)


def remember(tab):
    state = getattr(tab, '_sessions', {}).get(tab._agent_session_id)
    progress = getattr(tab, '_run_progress', None)
    if state is not None and isinstance(progress, RunProgress):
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
