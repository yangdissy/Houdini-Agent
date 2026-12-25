"""Run one bounded synthetic probe on the agent worker thread."""
import json
import os
from pathlib import Path
import tempfile
import threading

from .isolated_runner import IsolatedProcessRunner

_SLOT = threading.BoundedSemaphore(1)


def run_probe(arguments, cancelled):
    fixture = arguments.get('fixture')
    scale = arguments.get('scale', 2)
    payload = str(scale)
    if fixture in ('sop_search', 'hom_chain'):
        if fixture == 'hom_chain':
            from .hom_chain import validate
        else:
            from .sop_search import validate
        try:
            validate(arguments)
            payload = json.dumps(arguments, separators=(',', ':'), allow_nan=False)
        except (SyntaxError, ValueError, TypeError, OverflowError) as exc:
            return {'success': False, 'error': 'Invalid synthetic probe arguments for ' + fixture + ' ' + str(exc)[:160]}
    elif (fixture not in ('vex_points', 'hda_roundtrip')
            or set(arguments) - ({'fixture', 'scale'} if fixture == 'vex_points' else {'fixture'})
            or type(scale) is not int or not 1 <= scale <= 100):
        return {'success': False, 'error': 'Invalid synthetic probe arguments'}
    hfs = os.environ.get('HFS')
    executable = Path(hfs or '') / 'bin' / ('hython.exe' if os.name == 'nt' else 'hython')
    if not hfs or not executable.is_absolute() or not executable.is_file():
        return {'success': False, 'error': 'No hython in the host HFS. No fallback executable used.'}
    if cancelled() or not _SLOT.acquire(blocking=False):
        return {'success': False, 'error': 'Probe stopped or busy'}
    try:
        worker = Path(__file__).resolve().with_name('probe_worker.py')
        with tempfile.TemporaryDirectory(prefix='ha-probe-') as temp:
            runner = IsolatedProcessRunner(Path(temp) / 'runs', timeout=60)
            result = runner.run(executable, [str(worker), fixture, payload],
                                repository_root=Path(temp), cancelled=cancelled)
            if result.status != 'passed':
                return {'success': False, 'error': 'Isolated probe ' + result.status}
            rows = [line[9:] for line in result.stdout.splitlines() if line.startswith('HA_PROBE ')]
            if len(rows) != 1 or len(rows[0]) > (4096 if fixture == "sop_search" else 2048):
                raise ValueError('Missing or ambiguous probe result')
            data = json.loads(rows[0])
            if (not isinstance(data, dict) or data.get('fixture') != fixture or not data.get('checks')
                    or not data.get('version')):
                raise ValueError('Invalid probe result')
            if fixture in ('sop_search', 'hom_chain') and data['checks'].get('target_met') is not True:
                return {'success': False, 'scope': 'synthetic_only', 'data': data,
                        'error': 'Synthetic search missed the target within budget. ' + rows[0]}
            if fixture == 'hom_chain':
                from .hom_chain import script
                validate({'fixture': 'hom_chain', 'steps': data['checks']['steps']})
                data['code'] = script()
                return {'success': True, 'scope': 'synthetic_only', 'data': data,
                        'result': 'Synthetic only. Reuse code with confirmed inputs.parent_path, '
                                  'tested inputs.steps and hom_checks only if live edits were requested. '
                                  + json.dumps(data, ensure_ascii=False)}
            return {'success': True, 'scope': 'synthetic_only', 'data': data,
                    'result': 'Isolated fixture only. No production scene verified. ' + rows[0]}
    except Exception as exc:
        return {'success': False, 'error': 'Isolated probe failed: ' + type(exc).__name__}
    finally:
        _SLOT.release()
