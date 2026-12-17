# -*- coding: utf-8 -*-
"""Pure-Python workspace manifest and transactional file persistence."""

import json
import os
import shutil
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Mapping, Optional, Sequence, Tuple

from .cache_records import SessionCacheRecord
from .session_state import SessionState


MANIFEST_NAME = 'sessions_manifest.json'
CLEAR_MARKER_NAME = 'sessions_cleared.json'


@dataclass
class WorkspaceRestorePlan:
    active_session_id: str
    sessions: List[Tuple[str, str, SessionState]]
    manifest_exists: bool
    cleared: bool = False


def active_session_id(manifest_tabs: Sequence[dict], requested_id: str) -> str:
    saved_ids = [tab.get('session_id') for tab in manifest_tabs if tab.get('session_id')]
    return requested_id if requested_id in saved_ids else (saved_ids[0] if saved_ids else '')


def build_manifest(manifest_tabs: Sequence[dict], requested_id: str) -> dict:
    return {
        'version': '1.0',
        'active_session_id': active_session_id(manifest_tabs, requested_id),
        'tabs': list(manifest_tabs),
    }


def _clear_token(cache_dir: Path) -> Optional[str]:
    try:
        with (cache_dir / CLEAR_MARKER_NAME).open(encoding='utf-8') as stream:
            marker = json.load(stream)
    except (FileNotFoundError, ValueError):
        return None
    token = marker.get('cleared_at') if isinstance(marker, dict) else None
    return token if isinstance(token, str) and token else None


def _manifest_for_save(cache_dir: Path, tabs: Sequence[dict], requested_id: str) -> dict:
    manifest = build_manifest(tabs, requested_id)
    if tabs:
        token = _clear_token(cache_dir)
        if token:
            # This publication supersedes this specific clear, not a subsequent one.
            manifest['supersedes_clear'] = token
    return manifest


def atomic_write_json(path: Path, data: dict, indent: int = 2) -> None:
    staged = _stage_json(path, data, indent)
    try:
        os.replace(str(staged), str(path))
    finally:
        staged.unlink(missing_ok=True)


def _same_json_value(disk, current) -> bool:
    # Python 的 == 会把嵌套的 true、1、1.0 视为相等；JSON 写回不能混淆它们。
    if disk is current:
        return True
    kind = type(disk)
    if kind is not type(current):
        return False
    if kind is dict:
        return (list(disk) == list(current)
                and all(_same_json_value(value, current[key]) for key, value in disk.items()))
    if kind is list:
        return len(disk) == len(current) and all(_same_json_value(a, b) for a, b in zip(disk, current))
    if kind is float:
        return repr(disk) == repr(current)  # 包括 -0.0、NaN。
    return disk == current


def _stage_json(path: Path, data: dict, indent: int = 2) -> Path:
    # 恢复流程不会读取 .stage；不必再为它创建第二个临时文件。
    staged = path.with_name(f'.{path.name}.{uuid.uuid4().hex}.stage')
    stream = staged.open('x', encoding='utf-8')
    try:
        with stream:
            stream.write(json.dumps(data, ensure_ascii=False, indent=indent))
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return staged


def replace_file(source: Path, target: Path) -> None:
    os.replace(str(source), str(target))


def write_manifest(cache_dir: Path, manifest_tabs: Sequence[dict], requested_id: str,
                   indent: int = 2) -> None:
    atomic_write_json(cache_dir / MANIFEST_NAME, _manifest_for_save(cache_dir, manifest_tabs, requested_id), indent)
    _update_clear_marker(cache_dir, bool(manifest_tabs))


def save_workspace(cache_dir: Path, states: Mapping[str, SessionState],
                   tabs: Sequence[Tuple[str, str]], requested_id: str,
                   replace: Callable[[Path, Path], None] = replace_file) -> bool:
    """暂存变更的记录，先发布会话，再发布清单；发布失败时回滚。"""
    manifest_tabs = []
    staged_files = []
    empty_files = []
    manifest_target = cache_dir / MANIFEST_NAME
    staged_manifest = None

    backups = []
    retained_backups = set()
    try:
        for sid, label in tabs:
            state = states.get(sid)
            if not sid or state is None:
                continue
            target = cache_dir / f'session_{sid}.json'
            if not state.conversation_history:
                empty_files.append(target)
                continue
            record = state.to_cache_record().to_cache_data()
            manifest_tabs.append({'session_id': sid, 'tab_label': label, 'file': target.name})
            try:
                existing = json.loads(target.read_bytes().decode('utf-8'))
            except FileNotFoundError:
                pass
            else:
                if _same_json_value(existing, record):
                    continue
            staged_files.append((_stage_json(target, record), target, record))
        staged_manifest = _stage_json(manifest_target, _manifest_for_save(cache_dir, manifest_tabs, requested_id))

        for staged, target, record in staged_files:
            backup = cache_dir / f'.{target.name}.{uuid.uuid4().hex}.rollback'
            try:
                existing = json.loads(target.read_bytes().decode('utf-8'))
            except FileNotFoundError:
                backup = None
            else:
                history = record['conversation_history']
                saved_history = existing.get('conversation_history', [])
                if (existing.get('session_id') == record['session_id']
                        and existing.get('created_at') == record['created_at']
                        and len(saved_history) > len(history)
                        and _same_json_value(saved_history[:len(history)], history)):
                    continue
                shutil.copy2(str(target), str(backup))
            backups.append((target, backup))
            replace(staged, target)
        replace(staged_manifest, manifest_target)
    except Exception:
        for target, backup in reversed(backups):
            try:
                if backup is None:
                    if target.exists():
                        target.unlink()
                else:
                    for attempt in range(5):
                        try:
                            replace(backup, target)
                            break
                        except PermissionError:
                            if attempt == 4:
                                raise
                            time.sleep(0.05)
            except OSError as exc:
                if backup is not None:
                    retained_backups.add(backup)
                    print(f'[Cache] Rollback failed; old data retained at {backup}: {exc}')
        raise
    finally:
        for staged, _, _ in staged_files:
            if staged.exists():
                staged.unlink()
        if staged_manifest is not None:
            staged_manifest.unlink(missing_ok=True)
        for _, backup in backups:
            if backup is not None and backup not in retained_backups and backup.exists():
                backup.unlink()

    for path in empty_files:
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass
    _update_clear_marker(cache_dir, bool(manifest_tabs))
    return bool(manifest_tabs)


def load_restore_plan(cache_dir: Path, orphan_scan: Optional[bool] = None) -> WorkspaceRestorePlan:
    """Load plain records according to the existing clear-marker/orphan policy."""
    manifest_path = cache_dir / MANIFEST_NAME
    has_clear_marker = (cache_dir / CLEAR_MARKER_NAME).exists()
    manifest_exists = manifest_path.exists()
    manifest = {}
    tabs_info = []
    if manifest_exists:
        with open(manifest_path, 'r', encoding='utf-8') as stream:
            manifest = json.load(stream)
        tabs_info = list(manifest.get('tabs', []) or [])

    if has_clear_marker:
        token = _clear_token(cache_dir)
        if not tabs_info or not token or manifest.get('supersedes_clear') != token:
            return WorkspaceRestorePlan('', [], manifest_exists, cleared=True)
        # Only the listed tabs supersede the clear; unlisted files remain cleared.
        orphan_scan = False

    should_scan = not manifest_exists if orphan_scan is None else bool(orphan_scan)
    if should_scan:
        known = {tab.get('session_id') for tab in tabs_info if tab.get('session_id')}
        for path in sorted(cache_dir.glob('session_*.json')):
            sid = path.stem.replace('session_', '', 1)
            if sid in known:
                continue
            try:
                with open(path, 'r', encoding='utf-8') as stream:
                    record = SessionCacheRecord.from_cache_data(json.load(stream))
            except Exception:
                continue
            if not record.conversation_history:
                continue
            tabs_info.append({'session_id': sid, 'tab_label': _history_label(record.conversation_history),
                              'file': path.name})
            known.add(sid)

    sessions = []
    for tab in tabs_info:
        sid = tab.get('session_id', '')
        path = cache_dir / tab.get('file', '')
        if not sid or not path.exists():
            continue
        try:
            with open(path, 'r', encoding='utf-8') as stream:
                state = SessionState.from_cache_record(SessionCacheRecord.from_cache_data(json.load(stream)))
        except Exception:
            continue
        if state.conversation_history:
            sessions.append((sid, tab.get('tab_label', 'Chat'), state))
    requested = manifest.get('active_session_id', '')
    saved_tabs = [{'session_id': sid} for sid, _, _ in sessions]
    return WorkspaceRestorePlan(active_session_id(saved_tabs, requested), sessions, manifest_exists)


def _history_label(history: List[dict]) -> str:
    for message in history:
        content = message.get('content')
        if message.get('role') == 'user' and content:
            text = str(content)
            label = text[:18].replace('\n', ' ').strip() or 'Chat'
            return label + ('...' if len(text) > 18 else '')
    return 'Chat'


def _update_clear_marker(cache_dir: Path, has_sessions: bool) -> None:
    marker = cache_dir / CLEAR_MARKER_NAME
    if has_sessions:
        try:
            if marker.exists():
                marker.unlink()
        except OSError:
            pass
        return
    try:
        atomic_write_json(marker, {'version': '1.0', 'cleared_at': datetime.now().isoformat()})
    except OSError:
        pass