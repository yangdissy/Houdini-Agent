# -*- coding: utf-8 -*-
"""Pure-Python workspace manifest and transactional file persistence."""

import hashlib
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

from ..utils.team_memory_lock import publication_lock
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
        replace_file(staged, path)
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
    try:
        os.replace(str(source), str(target))
    except PermissionError as exc:
        # A short-lived Windows read handle can deny rename. Reuse the same
        # staged bytes once under the writer lock, without sleeping or unlinking.
        if target.name != MANIFEST_NAME or getattr(exc, 'winerror', None) not in (5, 32, 33):
            raise
        os.replace(str(source), str(target))


def _revision(record: dict) -> str:
    data = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(data.encode('utf-8')).hexdigest()


def _read_record(path):
    try:
        return json.loads(path.read_bytes().decode('utf-8'))
    except FileNotFoundError:
        return None


def _merge_tabs(cache_dir, tabs, versions):
    """Retain tabs this window never opened, or another writer changed before close."""
    if versions is None:
        return list(tabs)
    manifest = _read_record(cache_dir / MANIFEST_NAME) or {}
    cleared = _clear_token(cache_dir)
    if cleared and manifest.get('supersedes_clear') != cleared:
        return list(tabs)
    merged = list(tabs)
    present = {t['session_id'] for t in tabs}
    for item in manifest.get('tabs', []):
        sid = item['session_id']
        if sid in present:
            continue
        if sid in versions:
            current = _read_record(cache_dir / f'session_{sid}.json')
            if current is None or _revision(current) == versions[sid]:
                continue
        merged.append(item)
    return merged


def _remove_unchanged(cache_dir, ids, versions, published):
    keep = {tab['session_id'] for tab in published}
    for sid in ids:
        if sid in keep:
            continue
        target = cache_dir / f'session_{sid}.json'
        try:
            if versions is not None and sid in versions:
                current = _read_record(target)
                if current is not None and _revision(current) != versions[sid]:
                    continue
            target.unlink(missing_ok=True)
            if versions is not None:
                versions.pop(sid, None)
        except OSError:
            pass


def write_manifest(cache_dir: Path, manifest_tabs: Sequence[dict], requested_id: str,
                   indent: int = 2, *, versions=None, removed=()) -> None:
    target = cache_dir / MANIFEST_NAME
    with publication_lock(target):
        tabs = _merge_tabs(cache_dir, manifest_tabs, versions)
        atomic_write_json(target, _manifest_for_save(cache_dir, tabs, requested_id), indent)
        _remove_unchanged(cache_dir, removed, versions, tabs)
        _update_clear_marker(cache_dir, bool(tabs))


def save_workspace(cache_dir: Path, states: Mapping[str, SessionState],
                   tabs: Sequence[Tuple[str, str]], requested_id: str,
                   replace: Callable[[Path, Path], None] = replace_file, *, versions=None,
                   conflicts=None, blocking=True) -> bool:
    # Include the read, publication, rollback and empty-session cleanup in one lock.
    with publication_lock(cache_dir / MANIFEST_NAME, blocking=blocking):
        return _save_locked(cache_dir, states, tabs, requested_id, replace, versions, conflicts)


def _save_locked(cache_dir, states, tabs, requested_id, replace, versions, conflicts):
    """暂存变更的记录，先发布会话，再发布清单；发布失败时回滚。"""
    manifest_tabs = []
    staged_files = []
    empty_ids = []
    revisions = {}
    archived = []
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
                empty_ids.append(sid)
                continue
            record = state.to_cache_record().to_cache_data()
            existing = _read_record(target)
            baseline = versions.get(sid) if versions is not None else None
            current = _revision(record)
            if baseline and existing is None:
                # Another window deliberately removed this tab. Do not resurrect it on exit.
                if current != baseline:
                    archive = cache_dir / f'archive_conflict_{sid}_{current[:20]}.json'
                    if not archive.exists():
                        atomic_write_json(archive, record)
                        archived.append(archive.name)
                continue
            manifest_tabs.append({'session_id': sid, 'tab_label': label, 'file': target.name})
            if existing is not None:
                if _same_json_value(existing, record):
                    revisions[sid] = current
                    continue
                remote = _revision(existing)
                if baseline != remote:
                    if baseline == current:
                        continue
                    old = existing.get('conversation_history', [])
                    new = record['conversation_history']
                    same_origin = existing.get('created_at') == record.get('created_at')
                    if same_origin and len(old) > len(new) and _same_json_value(old[:len(new)], new):
                        continue
                    # Diverged histories, or competing changes to the same turn's metadata.
                    if not (same_origin and _same_json_value(old, new[:len(old)]) and
                            (len(new) > len(old) or not baseline)):
                        archive = cache_dir / f'archive_conflict_{sid}_{remote[:20]}.json'
                        if not archive.exists():
                            atomic_write_json(archive, existing)
                            archived.append(archive.name)
            revisions[sid] = current
            staged_files.append((_stage_json(target, record), target, record))
        manifest_tabs = _merge_tabs(cache_dir, manifest_tabs, versions)
        staged_manifest = _stage_json(manifest_target, _manifest_for_save(cache_dir, manifest_tabs, requested_id))

        for staged, target, record in staged_files:
            backup = cache_dir / f'.{target.name}.{uuid.uuid4().hex}.rollback'
            try:
                existing = json.loads(target.read_bytes().decode('utf-8'))
            except FileNotFoundError:
                backup = None
            else:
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

    if versions is not None:
        versions.update(revisions)
    if conflicts is not None:
        conflicts.extend(archived)
    _remove_unchanged(cache_dir, empty_ids, versions, manifest_tabs)
    _update_clear_marker(cache_dir, bool(manifest_tabs))
    return bool(manifest_tabs)


def load_restore_plan(cache_dir: Path, orphan_scan: Optional[bool] = None, *, versions=None) -> WorkspaceRestorePlan:
    with publication_lock(cache_dir / MANIFEST_NAME):
        return _load_locked(cache_dir, orphan_scan, versions)


def _load_locked(cache_dir, orphan_scan, versions):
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
                raw = json.load(stream)
                state = SessionState.from_cache_record(SessionCacheRecord.from_cache_data(raw))
                if versions is not None:
                    versions[sid] = _revision(raw)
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
