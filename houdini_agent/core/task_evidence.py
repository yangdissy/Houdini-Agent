"""Run-local observations. Only the Houdini dispatch path supplies measurements."""
import math
import re
from datetime import datetime, timezone

from ..utils.tool_registry import _MUTATING_TOOLS, is_fx_observation

_GEOMETRY = {'get_geometry_summary', 'temporary_auto_validate_geometry'}
_WRITES = _MUTATING_TOOLS | {'set_update_mode', 'set_viewport_camera', 'cook_node'}
_OBSERVED = _WRITES | _GEOMETRY | {'get_parameter_schema', 'verify_network'}
_METRICS = ('point_count', 'primitive_count', 'vertex_count', 'parameter')
_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
_PATH = re.compile(r'(?:/[\w.-]+)+')
CHECK_SCHEMA = {
    'type': 'array', 'maxItems': 12,
    'description': ('Optional final technical checks for explicit numeric goals only. '
                    'Use actual SOP paths and known frames. Never invent thresholds or substitute '
                    'a count for appearance. Use parameter only for scalar numeric parameters.'),
    'items': {'type': 'object', 'additionalProperties': False,
              'properties': {'node_path': {'type': 'string'}, 'frame': {'type': 'number'},
                             'metric': {'type': 'string', 'enum': list(_METRICS)},
                             'param_name': {'type': 'string'},
                             'expected': {'type': 'number'}},
              'required': ['node_path', 'frame', 'metric', 'expected']},
}


def _number(value):
    return type(value) in (int, float) and abs(value) <= 2**53 and math.isfinite(value)


def validate_checks(checks):
    if not isinstance(checks, list) or len(checks) > 12:
        raise ValueError('Expected at most 12 acceptance_checks.')
    result = []
    for item in checks:
        if not isinstance(item, dict):
            raise ValueError('Each acceptance check must be an object.')
        path, metric = item.get('node_path'), item.get('metric')
        param = metric == 'parameter'
        fields = {'node_path', 'metric', 'frame', 'expected'}
        if param:
            fields.add('param_name')
        if (set(item) != fields or metric not in _METRICS
                or not isinstance(path, str) or len(path) > 256 or not _PATH.fullmatch(path)
                or any(part in ('.', '..') for part in path.split('/'))
                or not _number(item['frame']) or not _number(item['expected'])
                or (param and (not isinstance(item['param_name'], str)
                               or not _NAME.fullmatch(item['param_name']) or len(item['param_name']) > 100))
                or (not param and (type(item['expected']) is not int or item['expected'] < 0))):
            raise ValueError('Invalid acceptance check. Specify an absolute path, frame, metric and numeric expected value.')
        result.append(dict(item))
    return result


def describe_checks(checks):
    return '\n'.join(f"{c['node_path']} @ F{c['frame']}  {c.get('param_name', c['metric'])} = {c['expected']}"
                     for c in checks)


class TaskEvidence:
    """Never use stored references, cached results or model-written summaries as live samples."""

    def __init__(self, checks=None):
        self.checks = validate_checks([] if checks is None else checks)
        self.samples = {}
        self.writes = 0
        self.executed = 0
        self.last_write = None
        self.last_read = None
        self.uncertain = False
        self.scene = None

    def invalidate(self):
        self.samples.clear()
        self.last_read = None

    def observe(self, name, args, result, *, frame, version, scene, hou, receipt=None):
        if name not in _OBSERVED:
            return
        if args.get('dry_run') or result.get('dry_run'):
            return
        if self.scene is not None and scene != self.scene:
            self.invalidate()
        self.scene = scene
        if is_fx_observation(name, args):
            if (result.get("restore_succeeded") is False or result.get("scene_consistency") == "unknown"
                    or result.get("scene_changed") or result.get("_node_changes")):
                self.invalidate()
                self.uncertain = True
            return
        if (name == "visual_trial" and result.get("restore_succeeded") is True
                and not result.get("scene_changed") and result.get("scene_consistency") != "unknown"):
            return
        if (name == "build_fx_branch" and result.get("success") and result.get("scene_changed") is False):
            return
        v = result.get('verification') or {}
        fresh = result.get('freshness') or {}
        data = result.get('data')
        data = data if isinstance(data, dict) else {}
        path = (v.get('node_path') or data.get('node_path') or fresh.get('target')
                or args.get('node_path') or args.get('parent_path') or args.get('to_path'))
        path = path if isinstance(path, str) and len(path) <= 256 and _PATH.fullmatch(path) else ''
        stamp = dict(tool=name, node_path=path, frame=frame, houdini_version=version,
                     observed_at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
        if isinstance(receipt, str) and receipt:
            stamp['operation_ref'] = receipt
        success = result.get('success') is True and not result.get('partial')
        if name in _WRITES:
            # Even a failed tool may already have changed the scene.
            self.invalidate()
            self.writes += 1
            self.executed += int(success)
            self.last_write = dict(stamp, success=success)
            if not success:
                self.uncertain = True
                return
            if v.get('status') == 'verified' and path:
                self.last_read = stamp
            return

        geometry = name in _GEOMETRY
        if geometry or name == 'get_parameter_schema':
            # A failed repeat must not leave an earlier positive measurement in place.
            for index, check in enumerate(self.checks):
                if (not geometry and success and fresh.get('status') == 'fresh'
                        and not any(p.get('name') == check.get('param_name') for p in data.get('parameters', []))):
                    continue
                if (check['node_path'] in (path, args.get('node_path')) and check['frame'] == frame
                        and (check['metric'] != 'parameter') == geometry):
                    self.samples.pop(index, None)
        if (not success or not path or not _number(frame) or not version or not scene
                or fresh.get('status') != 'fresh' or fresh.get('read_succeeded') is not True
                or result.get('health') != 'healthy' or data.get('errors')
                or (result.get('restore_attempted') and result.get('restore_succeeded') is not True)):
            self.last_read = None
            return
        if name == 'verify_network':
            self.last_read = stamp
            return
        self.last_read = None
        if data.get('node_path') != args.get('node_path') or fresh.get('target') != path:
            return
        if geometry:
            if name == 'temporary_auto_validate_geometry':
                if fresh.get('cook_succeeded') is not True or result.get('restore_succeeded') is not True:
                    return
            elif data.get('manual_mode') is not False or data.get('update_mode') in (None, 'unknown'):
                return
            node = hou.node(path)
            if not node or node.needsToCook() or node.errors() or data.get('cook_state') != 'cooked':
                return
        self.last_read = stamp
        for index, check in enumerate(self.checks):
            if check['node_path'] != path or check['frame'] != frame:
                continue
            if check['metric'] == 'parameter':
                if geometry:
                    continue
                value = next((p.get('current_value') for p in data.get('parameters', [])
                              if p.get('name') == check['param_name']), None)
            elif geometry:
                value = data.get(check['metric'])
            else:
                continue
            if _number(value):
                self.samples[index] = dict(stamp, actual=value)

    def check_scene(self):
        """A different HIP at handoff cannot inherit the previous scene's observations."""
        if self.scene is None:
            return
        try:
            import hou
            if hou.hipFile.path() == self.scene:
                return
        except Exception:
            pass
        self.invalidate()
        self.uncertain = True

    def report(self, complete=True):
        checks = []
        for i, check in enumerate(self.checks):
            sample = self.samples.get(i)
            status = 'missing'
            if sample:
                status = 'passed' if sample['actual'] == check['expected'] else 'mismatch'
            checks.append(dict(check, status=status, evidence=sample))
        states = {item['status'] for item in checks}
        if not complete or self.uncertain:
            status = 'unverified'
        elif 'mismatch' in states:
            status = 'mismatch'
        elif 'missing' in states:
            status = 'unverified'
        elif checks:
            status = 'passed'
        else:
            status = 'review_required'
        return dict(status=status, checks=checks, latest_read=self.last_read, latest_write=self.last_write,
                    executed=self.executed, uncertain=self.uncertain)

    def compaction_state(self):
        import json
        pending = [i + 1 for i, c in enumerate(self.report()['checks']) if c['status'] != 'passed']
        facts = dict(write_attempts=self.writes, succeeded=self.executed, last_write=self.last_write,
                     last_read=self.last_read, uncertain=self.uncertain, outstanding_check_numbers=pending)
        return ("Host observations only. Recheck before editing. Never repeat uncertain writes. "
                + json.dumps(facts, ensure_ascii=False))

    def review_prompt(self, *, read_only=False):
        report = self.report()
        correction = ("Read-only review. Do not correct or repeat writes." if read_only else
                      "Correct only confirmed discrepancies within the original authorization, then read back.")
        issues = [dict(c, evidence=(c['evidence'] or {}).get('actual'))
                  for c in report['checks'] if c['status'] != 'passed']
        return (
            f"[Execution Check] Successful writes: {self.executed}. Latest readback: {self.last_read}. "
            f"Uncertain writes: {self.uncertain}. Outstanding technical checks: {issues}. "
            "Compare the original request to post-edit observations. Use safe read-only checks for gaps. "
            "Use get_parameter_schema for scalar parameters and get_geometry_summary for counts. "
            "Respect cook restrictions. Never replay uncertain writes or change frames just to pass checks. "
            f"{correction} "
            "Report scope, missing evidence and subjective decisions separately. If blocked, stop and explain."
        )


def record_host_result(tab, name, args, result, operation_id=None):
    """Called only on the main thread, before results are cached or sent to the model."""
    evidence = getattr(getattr(tab, '_run_progress', None), 'evidence', None)
    if not isinstance(evidence, TaskEvidence) or not isinstance(result, dict):
        return
    if name not in _OBSERVED:
        return
    try:
        import hou
        executor = getattr(tab, '_houdini_main_thread_executor', None)
        receipt = executor.operation_reference(operation_id) if operation_id is not None else None
        evidence.observe(name, args, result, frame=hou.frame(), version=hou.applicationVersionString(),
                         scene=hou.hipFile.path(), hou=hou, receipt=receipt)
    except Exception:
        # Measurement failures must not turn an applied write into a retryable tool error.
        evidence.invalidate()
        evidence.uncertain = True


def format_report(report):
    from ..ui.i18n import tr
    lines = []
    if report['executed']:
        lines.append(tr('ai.audit_writes', report['executed']))
    last = report['latest_read']
    if last:
        lines.append(tr('ai.audit_read', last['node_path'], last['frame'], last['observed_at']))
    else:
        lines.append(tr('ai.audit_no_read'))
    if report['uncertain']:
        lines.append(tr('ai.audit_unknown'))
    if report['status'] == 'passed':
        lines.append(tr('ai.check_passed'))
    elif report['status'] == 'mismatch':
        lines.append(tr('ai.check_mismatch'))
    elif report['status'] == 'unverified':
        lines.append(tr('ai.audit_pending'))
    for check in report['checks']:
        value = (check.get('evidence') or {}).get('actual', '?')
        symbol = {'passed': '✓', 'mismatch': '✗', 'missing': '?'}[check['status']]
        lines.append(f"- {symbol} {describe_checks([check])} → {value}")
    lines.append(tr('ai.audit_review'))
    return '\n'.join(lines)
