"""Phase 2: synthetic user data only. No production credentials or network."""
import json
import multiprocessing
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest

from houdini_agent.core.houdini_main_thread_executor import HoudiniMainThreadExecutor
from houdini_agent.core.session_state import SessionState
from houdini_agent.core.workspace_persistence import load_restore_plan, save_workspace, write_manifest
from houdini_agent.utils.team_memory_document import procedural_eligibility, semantic_eligibility
from houdini_agent.utils.team_memory_settings import (
    is_team_export_enabled, mark_team_export_notice_shown, set_team_export_enabled,
)


def _save(root, states, versions=None):
    return save_workspace(root, states, [(k, k) for k in states], 'main', versions=versions)


def _open(root):
    versions = {}
    plan = load_restore_plan(root, versions=versions)
    return {k: state for k, _, state in plan.sessions}, versions


def _worker(directory, name, barrier):
    root = Path(directory)
    states, versions = _open(root)
    states['main'].conversation_history.append({'role': 'assistant', 'content': name})
    states[name] = SessionState(name, 'now', [{'role': 'user', 'content': name}])
    barrier.wait(25)
    assert _save(root, states, versions)


def _initial(root):
    _save(root, {'main': SessionState('main', 'now', [{'role': 'user', 'content': 'base'}])})


def test_parallel_publish_preserves_both_histories_and_unseen_tabs(tmp_path):
    _initial(tmp_path)
    ctx = multiprocessing.get_context('spawn')
    barrier = ctx.Barrier(2)
    workers = [ctx.Process(target=_worker, args=(str(tmp_path), name, barrier)) for name in ('A', 'B')]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(40)
        if worker.is_alive():
            worker.terminate()
            worker.join()
        assert worker.exitcode == 0
    states, _ = _open(tmp_path)
    assert set(states) == {'A', 'B', 'main'}
    archive, = tmp_path.glob('archive_conflict_*.json')
    saved = json.loads(archive.read_text(encoding='utf-8'))
    assert {saved['conversation_history'][-1]['content'],
            states['main'].conversation_history[-1]['content']} == {'A', 'B'}


def test_stale_exit_and_close_cannot_overwrite_later_work(tmp_path):
    _initial(tmp_path)
    a, va = _open(tmp_path)
    b, vb = _open(tmp_path)
    a['main'].conversation_history.append({'content': 'A'})
    _save(tmp_path, a, va)
    _save(tmp_path, b, vb)
    write_manifest(tmp_path, [], '', versions=vb, removed=['main'])
    assert _open(tmp_path)[0]['main'].conversation_history[-1]['content'] == 'A'
    assert not list(tmp_path.glob('archive_conflict*'))
    write_manifest(tmp_path, [], '', versions=va, removed=['main'])
    _save(tmp_path, b, vb)
    assert not _open(tmp_path)[0]
    b['main'].conversation_history.append({'content': 'B'})
    _save(tmp_path, b, vb)
    assert not _open(tmp_path)[0]
    archive, = tmp_path.glob('archive_conflict*')
    assert json.loads(archive.read_text(encoding='utf-8'))['conversation_history'][-1]['content'] == 'B'


def test_new_user_shares_by_default_but_opt_out_and_invalid_settings_stay_off(tmp_path):
    with patch('shared.user_paths.get_repo_root', return_value=str(tmp_path)):
        user = 'example'
        assert is_team_export_enabled(user)
        mark_team_export_notice_shown(user)
        assert is_team_export_enabled(user)
        set_team_export_enabled(user, False)
        mark_team_export_notice_shown(user)
        assert not is_team_export_enabled(user)
        set_team_export_enabled(user, True)
        assert is_team_export_enabled(user)
        path = tmp_path / 'cache' / 'users' / user / 'memory' / 'team_export_settings.json'
        for invalid in ('{"enabled":"false"}', '{}', 'bad', '{"enabled":1}', '[]'):
            path.write_text(invalid)
            assert not is_team_export_enabled(user)


@pytest.mark.parametrize('text', [
    '当前项目 /obj/demo_test/output', '导出到/obj/geo1', 'file Z:/show/shot.bgeo',
    r'file \\server\projects\shot', '用户明确否定过这种做法', 'artist@example.com',
])
def test_same_context_filter_for_strategy_and_rule(text):
    strategy = NS(strategy_name='check', description=text, usage_count=4, success_rate=0.9)
    rule = NS(category='workflow', abstraction_level=3, confidence=0.9, rule=text)
    assert not semantic_eligibility(rule)[0]
    assert not procedural_eligibility(strategy)[0]
    strategy.strategy_name, strategy.description = text, 'check'
    assert not procedural_eligibility(strategy)[0]


def test_receipts_are_filtered_before_limiting():
    sid = 'A'
    executor = HoudiniMainThreadExecutor(None, None, None, session_id_provider=lambda: sid)
    first = executor._create_receipt(1, 'inspect_node', 1)
    sid = 'B'
    executor._create_receipt(2, 'inspect_node', 1)
    assert not executor.get_operation_status(first['operation_id'], session_id=sid)
    assert executor.list_operation_receipts(1, session_id='A') == [first]
    assert executor.list_operation_receipts(1, session_id='') == []
