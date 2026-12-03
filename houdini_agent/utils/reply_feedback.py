"""Reply feedback outbox and shared developer inbox (no shared SQLite locks)."""
import json
import os
import threading
from functools import lru_cache
from pathlib import Path
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL


_sync_lock = threading.Lock()


@lru_cache(maxsize=1)
def app_version():
    try:
        return (Path(__file__).resolve().parents[2] / 'VERSION').read_text(encoding='utf-8').strip()
    except OSError:
        return 'unknown'


def reply_key(username, session, request, answer, occurrence):
    return uuid5(NAMESPACE_URL, json.dumps([username, session, request, answer, occurrence], ensure_ascii=False)).hex


def last_vote(reply_id, outbox):
    try:
        return json.loads((outbox / 'state' / (UUID(reply_id).hex + '.json')).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}


def sync_background():
    if not _sync_lock.acquire(False):
        return
    def work():
        try:
            flush(local_outbox(), shared_inbox())
        finally:
            _sync_lock.release()
    threading.Thread(target=work, name='reply-feedback-sync', daemon=True).start()


def local_outbox():
    return Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'HoudiniAgent' / 'feedback-outbox'


def shared_inbox():
    return Path(__file__).resolve().parents[2] / 'cache' / 'feedback'


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.' + uuid4().hex + '.tmp')
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        temp.replace(path)
    finally:
        if temp.exists():
            temp.unlink()


def enqueue(record, outbox):
    key = UUID(record['reply_id']).hex
    revision = int(record['revision'])
    _write(outbox / f'{key}-{revision:012d}.json', record)
    _write(outbox / 'state' / (key + '.json'), {field: record.get(field) for field in ('revision', 'positive', 'reason', 'note')})


def flush(outbox, inbox):
    for path in outbox.glob('*.json'):
        try:
            record = json.loads(path.read_text(encoding='utf-8'))
            _write(inbox / 'votes' / path.name, record)
            path.unlink()
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            continue


def review_status(reply_id, inbox):
    path = inbox / 'reviews' / (UUID(reply_id).hex + '.json')
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {'status': 'pending', 'version': ''}


def set_review(reply_id, status, version, inbox):
    if status not in ('pending', 'confirmed', 'fixed') or (status == 'fixed' and not version.strip()):
        raise ValueError('Invalid review status or missing fix version')
    _write(inbox / 'reviews' / (UUID(reply_id).hex + '.json'), {'status': status, 'version': version})


def active_records(inbox):
    latest = {}
    for path in sorted((inbox / 'votes').glob('*.json'), reverse=True):
        key = path.stem.partition('-')[0]
        if key not in latest:
            record = json.loads(path.read_text(encoding='utf-8'))
            if key != UUID(record['reply_id']).hex:
                raise ValueError('Reply ID mismatch')
            latest[key] = record
    return sorted((row for row in latest.values() if row['positive'] is not None),
                  key=lambda row: row['updated'], reverse=True)


def inbox_rows(inbox, username=None):
    rows = [(record, review_status(record['reply_id'], inbox)) for record in active_records(inbox)
            if username is None or record['username'] == username]
    rows.sort(key=lambda pair: not (pair[1]['status'] == 'pending' and pair[0].get('reason') == '做了不该做的事'))
    return rows