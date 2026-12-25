"""No network, real usage file or production identity is used in these tests."""
import json
import sys
import threading
import time
from unittest.mock import MagicMock, Mock

import pytest

if 'requests' not in sys.modules:
    sys.modules['requests'] = MagicMock(name='requests')

from houdini_agent.utils.ai_client import AIClient
from houdini_agent.utils.of3d_usage import Attempt, Observer, counters, task
from scripts.of3d_usage_report import DAY, report, start, summarize


USAGE = {'input_tokens': 100, 'input_tokens_details': {'cached_tokens': 45},
         'output_tokens': 20, 'output_tokens_details': {'reasoning_tokens': 8},
         'total_tokens': 120}


def fake_client(root, username='name_not_for_storage'):
    client = object.__new__(AIClient)
    client._of3d_observer = Observer(root, username)
    client._get_api_key = lambda p: 'key_not_for_storage'
    client._stop_event = threading.Event()
    client._max_retries = 2
    client._retry_delay = 0
    client._chunk_timeout = 1
    client._http_session = Mock()
    client._fit_messages_to_request_body_budget = lambda m, t: (m, 0)
    return client


def response(*events):
    r = MagicMock(status_code=200)
    r.__enter__.return_value = r
    r.iter_content.return_value = [('data: ' + json.dumps(e) + '\n\n').encode() for e in events]
    return r


def test_stream_retry_nonstream_and_redaction(tmp_path):
    now = int(time.time())
    cfg = start(tmp_path, now - DAY)
    client = fake_client(tmp_path)
    complete = response({'type': 'response.completed', 'response': {'usage': USAGE}})
    normal = response()
    normal.json.return_value = {'usage': USAGE, 'output': []}
    failure = response({'type': 'response.incomplete',
                        'response': {'usage': {'total_tokens': 5}, 'error': 'private-error'}})
    client._http_session.post.side_effect = [response(), complete, normal, failure]
    text = [{'role': 'user', 'content': 'private-prompt'}]
    with task('agent'):
        assert list(client.chat_stream(text, model='gpt-6-sol', provider='of3d'))[-1]['type'] == 'done'
        assert client.chat(text, model='gpt-6-sol', provider='of3d')['ok']
    assert list(client.chat_stream(text, model='gpt-6-sol', provider='of3d'))[-1]['type'] == 'error'
    assert client._of3d_observer.flush(5)
    data = next((tmp_path / 'events').glob('*.jsonl')).read_text()
    assert not any(key in data for key in ('not_for_storage', 'private-prompt', 'private-error', 'input_tokens_details'))
    groups, totals, bad = summarize(tmp_path, cfg, now + 10)
    assert bad == 0 and totals['requests'] == 4 and totals['retries'] == 1
    assert totals['errors'] == 2 and totals['missing'] == 1 and totals['partial'] == 1
    assert totals['total_tokens'] == 245
    assert totals['prompt_tokens'] == 200 and totals['reasoning_tokens'] == 16
    assert totals['cache_hit_tokens'] == 90
    assert len(groups['tasks']) == 1 and groups['modes']['agent']['requests'] == 3


def test_two_process_writers_deduplicate_and_bound_dates(tmp_path):
    now = int(time.time())
    cfg = start(tmp_path, now - 2 * DAY)
    with pytest.raises(FileExistsError):
        start(tmp_path, now)
    for username in ('ARTIST', 'artist', 'other'):
        client = fake_client(tmp_path, username)
        for when in (cfg['start'] - 1, now, now + 7 * DAY):
            with task('ask'):
                meter = Attempt(client, 'model')
                meter.start = when
                meter.response({'usage': USAGE}, client._parse_usage)
                meter.finish()
                meter.finish()
        assert client._of3d_observer.flush(5)
    paths = list((tmp_path / 'events').glob('*.jsonl'))
    assert len(paths) == 3
    (tmp_path / 'events' / 'dup.jsonl').write_bytes(paths[0].read_bytes() + b'{bad\n')
    first, totals, invalid = summarize(tmp_path, cfg, cfg['start'] + 7 * DAY)
    assert invalid == 1 and len(first['users']) == 2
    assert totals['total_tokens'] == 360
    assert '720' in report(tmp_path, cfg, cfg['end'], 14, tmp_path / 'out')
    assert len(list((tmp_path / 'out').glob('*.csv'))) == 5
    assert '360' in report(tmp_path, cfg, cfg['end'], 7)


@pytest.mark.parametrize('enabled', [True, False])
def test_disabled_expired_or_absent(tmp_path, enabled):
    client = fake_client(tmp_path)
    Attempt(client, 'model').finish()
    assert client._of3d_observer.flush(5)
    assert not (tmp_path / 'events').exists()
    now = int(time.time())
    cfg = start(tmp_path, now - 14 * DAY if enabled else now)
    cfg['enabled'] = enabled
    (tmp_path / 'pilot.json').write_text(json.dumps(cfg))
    Attempt(client, 'model').finish()
    assert client._of3d_observer.flush(5)
    assert not (tmp_path / 'events').exists()


def test_closed_stream_missing_and_unavailable_writer(tmp_path, monkeypatch):
    from houdini_agent.utils.ai_client import requests
    monkeypatch.setattr(requests.exceptions, 'Timeout', TimeoutError)
    monkeypatch.setattr(requests.exceptions, 'ConnectionError', ConnectionError)
    monkeypatch.setattr(requests.exceptions, 'ChunkedEncodingError', EOFError)
    cfg = start(tmp_path, int(time.time()) - 1)
    client = fake_client(tmp_path)
    client._http_session.post.return_value = response({'type': 'response.output_text.delta', 'delta': 'hi'})
    stream = client.chat_stream([], model='gpt-6-sol', provider='of3d')
    assert next(stream)['content'] == 'hi'
    stream.close()
    assert client._of3d_observer.flush(5)
    _, counts, _ = summarize(tmp_path, cfg, cfg['end'])
    assert counts['errors'] == counts['missing'] == 1
    client._of3d_observer.submit = Mock(side_effect=OSError())
    client._http_session.post.return_value = response({'type': 'response.completed', 'response': {'usage': USAGE}})
    assert list(client.chat_stream([], model='gpt-6-sol', provider='of3d'))[-1]['type'] == 'done'


def test_missing_vs_zero():
    assert counters({}, AIClient._parse_usage) is None
    assert counters({'input_tokens': 23}, AIClient._parse_usage) is None
    assert counters({'total_tokens': 0}, AIClient._parse_usage) == {'total_tokens': 0}

def test_http_breakdown_without_payload_or_key(tmp_path):
    cfg = start(tmp_path, int(time.time()) - 10)
    client = fake_client(tmp_path)
    r = response()
    r.status_code = 503
    f = response()
    f.status_code = 401
    f.json.return_value = {'error': {'message': 'private-message'}}
    client._http_session.post.side_effect = [r, f, f]
    assert list(client.chat_stream([], provider='of3d'))[-1]['type'] == 'error'
    assert not client.chat([], provider='of3d')['ok']
    assert client._of3d_observer.flush(5)
    text = report(tmp_path, cfg, cfg['end'], 14)
    assert 'stream | http | 503 | http_error | 1 | 0' in text
    assert 'stream | http | 401 | http_error | 1 | 1' in text
    assert 'nonstream | http | 401 | http_error | 1 | 0' in text
    assert '无法估算' in text
    for path in (tmp_path / 'events').glob('*.jsonl'):
        raw = path.read_text(encoding='utf-8')
        assert 'private-message' not in raw and 'key_not_for_storage' not in raw


def test_site_key_precedence_and_missing(tmp_path, monkeypatch):
    import base64
    from houdini_agent.utils import ai_client
    monkeypatch.setattr(ai_client, '__file__', str(tmp_path / 'pkg' / 'utils' / 'ai_client.py'))
    path = tmp_path / 'config' / 'of3d_site.json'
    path.parent.mkdir()
    c = object.__new__(AIClient)
    c._username = None
    c._api_keys = {'of3d': ''}
    assert not c.has_api_key('of3d') and not c._site_of3d_key()
    for data in ({}, {'enabled': True, 'key_b64': '!!!'}, {'enabled': False, 'key_b64': 'QQ=='}):
        path.write_text(json.dumps(data))
        assert not c._site_of3d_key()
    path.write_text(json.dumps({'enabled': True, 'key_b64': base64.b64encode(b'test-site').decode()}))
    assert c._site_of3d_key() == 'test-site'
    monkeypatch.setenv('OF3D_API_KEY', 'personal')
    assert c._read_api_key('of3d') == 'personal'
    c._api_keys['of3d'] = 'test-site'
    assert c.has_api_key('of3d') and 'test-site' not in c.get_masked_key('of3d')
