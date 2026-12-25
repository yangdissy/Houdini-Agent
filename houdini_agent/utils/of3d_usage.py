"""Opt-in OF3D pilot. Only numeric accounting data crosses the writer boundary."""
import atexit
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import logging
from pathlib import Path
import queue
import re
import threading
import time
import uuid


_TASK = ContextVar('of3d_task', default=('other', ''))
_MODES = ('ask', 'agent', 'plan_planning', 'plan_executing')
_FIELDS = ('prompt_tokens', 'completion_tokens', 'reasoning_tokens',
           'cache_hit_tokens', 'cache_write_tokens', 'total_tokens')
_LOG = logging.getLogger(__name__)


@contextmanager
def task(mode):
    token = _TASK.set((mode if mode in _MODES else 'other', uuid.uuid4().hex))
    try:
        yield
    finally:
        _TASK.reset(token)


def counters(raw, parse):
    """Missing billing data is not a reported zero. Reasoning/cache are subsets."""
    if not isinstance(raw, dict):
        return None
    values = dict(raw)
    if 'input_tokens' in raw:
        values['prompt_tokens'] = raw['input_tokens']
    has_pair = (values.get('prompt_tokens') is not None and
                (values.get('output_tokens') is not None or values.get('completion_tokens') is not None))
    if not has_pair and values.get('total_tokens') is None:
        return None
    parsed = parse(values)
    counts = {k: int(parsed.get(k, 0)) for k in _FIELDS}
    if any(v < 0 for v in counts.values()):
        return None
    if not has_pair:
        return {'total_tokens': counts['total_tokens']}
    return counts


class Attempt:
    def __init__(self, client, model, retry=0, *, stream=True):
        self.sink = getattr(client, '_of3d_observer', None)
        self.start = int(time.time())
        self.mode, self.task_id = _TASK.get()
        self.model = model
        self.retry = retry
        self.transport = 'stream' if stream else 'nonstream'
        self.http_status = None
        self.stage = 'connect'
        self.status = 'interrupted'
        self.counts = None

    def received(self, status):
        if type(status) is int and 100 <= status <= 599:
            self.http_status = status
        self.stage = 'http'
        if self.http_status is not None and self.http_status != 200:
            self.status = 'http_error'
            return False
        self.stage = 'events' if self.transport == 'stream' else 'json'
        return True

    def response(self, obj, parse):
        self.stage = 'response'
        if self.sink is None:
            return
        try:
            self.status = {'failed': 'failed', 'incomplete': 'incomplete'}.get(
                obj.get('status'), 'completed')
            self.counts = counters(obj.get('usage'), parse)
        except Exception:
            self.counts = None

    def finish(self):
        sink, self.sink = self.sink, None
        if sink is None:
            return
        try:
            model = str(self.model)
            sink.submit({
                'id': uuid.uuid4().hex, 'time': self.start,
                'model': model if re.fullmatch(r'[a-zA-Z0-9._:/+-]{1,96}', model) else 'other',
                'mode': self.mode, 'task': self.task_id, 'retry': self.retry,
                'status': self.status, 'usage': self.counts,
                'transport': self.transport, 'stage': self.stage, 'http_status': self.http_status,
            })
        except Exception:
            _LOG.warning('OF3D usage observation unavailable')


class Observer:
    """One client per tab, one independent append file per writer. No shared DB locks."""

    def __init__(self, root, username):
        self.root = Path(root)
        self.username = (username or 'default').strip().lower()
        self.writer = uuid.uuid4().hex
        self.pending = queue.Queue(maxsize=512)
        self.lock = threading.Lock()
        self.thread = None
        self.disabled = False
        self.config = None
        self.warned = False

    def submit(self, row):
        if self.disabled:
            return
        with self.lock:
            self.pending.put_nowait(row)
            if self.thread is None:
                self.thread = threading.Thread(target=self._worker, name='OF3D usage', daemon=True)
                self.thread.start()
                atexit.register(self.flush)

    def flush(self, timeout=1.5):
        end = time.monotonic() + timeout
        while self.pending.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.01)
        return not self.pending.unfinished_tasks

    def _worker(self):
        while True:
            try:
                row = self.pending.get(timeout=30)
            except queue.Empty:
                with self.lock:
                    if not self.pending.empty():
                        continue
                    self.thread = None
                    atexit.unregister(self.flush)
                    return
            try:
                for attempt in range(3):
                    try:
                        self._append(row)
                        break
                    except OSError:
                        if attempt == 2:
                            raise
                        time.sleep(0.3 * (attempt + 1))
            except Exception:
                if not self.warned:
                    _LOG.warning('OF3D usage log unavailable. Check the shared directory.')
                    self.warned = True
            finally:
                self.pending.task_done()

    def _append(self, row):
        if self.config is None or time.monotonic() >= self.reload_at:
            try:
                self.config = json.loads((self.root / 'pilot.json').read_text(encoding='utf-8'))
                self.reload_at = time.monotonic() + 60
            except FileNotFoundError:
                self.config = None
                return
        config = self.config
        if not config.get('enabled') or row['time'] < config['start']:
            return
        if row['time'] >= config['end']:
            self.disabled = True
            return
        account = hashlib.sha256((config['salt'] + self.username).encode()).hexdigest()[:20]
        row['account'] = account if self.username != 'default' else 'unknown'
        folder = self.root / 'events'
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / (self.writer + '.jsonl')).open('ab') as stream:
            stream.write((json.dumps(row, separators=(',', ':')) + '\n').encode('utf-8'))
