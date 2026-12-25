import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from tests.test_import_smoke import _install_thirdparty_stubs
_install_thirdparty_stubs()

from houdini_agent.skills import list_skills
from houdini_agent.utils import fx_review, isolated_probe, sop_search
from houdini_agent.utils.ai_client import AIClient, HOUDINI_TOOLS
from houdini_agent.utils.mcp import client
from houdini_agent.utils.tool_registry import ToolRegistry


def test_discover_both_goals_with_one_budget():
    args = dict(query='这东西占多大位置，顺便看看是谁拖后腿',
                subgoals=['几何包围盒', 'SOP 性能瓶颈'], limit=3)
    names = [s['name'] for s in list_skills(**args)]
    assert {'get_bounding_info', 'analyze_cook_performance'} <= set(names)
    assert len(set(names)) == len(names) <= 3
    assert list_skills(query='等我确认再操作', subgoals=args['subgoals']) == []
    assert not list_skills(category='no_such_category', **args)
    with pytest.raises(ValueError):
        list_skills(query='模型', subgoals=['a'] * 3)
    result = object.__new__(client.HoudiniMCP)._tool_list_skills(args)
    assert result['success'] and all(name in result['result'] for name in names)


def test_tools_are_reachable_for_artist_requests():
    registry = ToolRegistry()
    registry.register_core_tools(HOUDINI_TOOLS)
    for query, name in [('帮我做调参实验', 'run_isolated_probe'), ('检查烟雾跨帧闪烁', 'cook_sample_frames')]:
        assert name in {s['function']['name'] for s in registry.select_tools_for_request(query)}


ARGS = dict(fixture='sop_search', expression='gain*cos(x-frame*0.1)', frames=[1, 8], gain_max=4, target=1)


@pytest.mark.parametrize('invalid', [
    dict(expression='gain;'), dict(expression='gain.__class__'), dict(expression='gain/foo'),
    dict(expression='gain*open(x)'), dict(expression='gain**2'), dict(expression='x'),
    dict(expression='gain*('), dict(expression='gain' + '*x' * 30), dict(target=float('nan')),
    dict(frames=[True]), dict(frames=[1, 1]), dict(frames=[1, 2, 3, 4]),
    dict(gain_max=float('inf')), dict(path='test.hip'), dict(scale=1)])
def test_invalid_experiment_never_launches(invalid):
    with patch.object(isolated_probe, 'IsolatedProcessRunner') as runner:
        assert isolated_probe.run_probe(dict(ARGS, **invalid), lambda: False)['error'].startswith('Invalid')
        runner.assert_not_called()


def test_actual_error_guides_search_and_budget_is_hard():
    assert '@Frame' in sop_search.validate(ARGS)
    result = sop_search.search(3, 4, lambda g: [g / 2, g * 2])
    assert result['target_met'] and result['best']['gain'] == 1.5
    missed = sop_search.search(7, 4, lambda g: [g])
    assert not missed['target_met'] and len(missed['trials']) == 8
    with pytest.raises(ValueError):
        sop_search.search(1, 2, lambda g: [float('nan')])


def test_unmet_probe_is_not_reported_as_success(monkeypatch, tmp_path):
    monkeypatch.setenv('HFS', str(tmp_path))
    row = json.dumps(dict(fixture='sop_search', version='test', checks=dict(target_met=False)))
    with patch.object(isolated_probe.Path, 'is_file', return_value=True), patch.object(
            isolated_probe, 'IsolatedProcessRunner') as runner:
        runner.return_value.run.return_value = SimpleNamespace(status='passed', stdout='HA_PROBE ' + row)
        result = isolated_probe.run_probe(ARGS, lambda: False)
        assert not result['success'] and result['scope'] == 'synthetic_only'


def test_review_sorts_and_distinguishes_insufficient_evidence():
    rows = [dict(frame=f, fx=dict(points=n)) for f, n in [(3, 90), (1, 100), (2, 0)]]
    report = fx_review.review('flip_particles', rows, True)
    assert report['status'] == 'review_needed'
    assert dict(frame=2, reason='empty_particles') in report['findings']
    assert fx_review.review('flip_particles', rows, False)['status'] == 'inconclusive'
    assert fx_review.review('flip_particles', rows[:1] * 2, True)['status'] == 'inconclusive'
    assert fx_review.review('flip_particles', rows[:2], True)['status'] == 'no_flags_in_samples'


def test_skip_huge_density_and_bound_particle_sample():
    geo = Mock()
    geo.intrinsicValue.return_value = 1
    field = geo.prims.return_value = [Mock()]
    field[0].attribValue.return_value = 'density'
    field[0].activeVoxelCount.return_value = 5000000
    assert fx_review.measure(geo, 'pyro_density')['unavailable'] == 'voxel_budget'
    field[0].volumeMax.assert_not_called()
    geo.intrinsicValue.return_value = 1000000
    geo.point.return_value.position.return_value = (0., 0., 0.)
    geo.point.return_value.attribValue.return_value = (0., 3., 4.)
    assert fx_review.measure(geo, 'flip_particles')['sample_max_speed'] == 5
    assert geo.point.call_count == 128
    geo.point.return_value.attribValue.return_value = (float('inf'), 0., 0.)
    assert fx_review.measure(geo, 'flip_particles')['anomaly'] == 'nonfinite_particle'


def test_preflight_still_blocks_solvers_and_no_geometry_is_inconclusive():
    from tests.test_frame_range_cooking import _HouStub, _Node
    mcp = object.__new__(client.HoudiniMCP)
    for kind in ['pyrosolver', 'flipsolver', 'null']:
        node = _Node(type_name=kind)
        host = _HouStub(node)
        with patch.object(client, 'hou', host):
            response = mcp._tool_cook_sample_frames(dict(node_path=node.path(), frames=[1, 3],
                                                        fx_review='pyro_density'))
        if kind != 'null':
            assert not response['success'] and not node.cook_calls and not node.geometry_calls
        else:
            assert response['data']['fx_review']['status'] == 'inconclusive'
            text = object.__new__(AIClient)._format_tool_result('cook_sample_frames', response)
            assert 'inconclusive' in text and '3.0' in text and host.frame() == 17.5


def test_manual_stale_output_cannot_become_an_empty_particle_finding():
    from tests.test_frame_range_cooking import _HouStub, _Node
    node = _Node()
    node.needsToCook = lambda now: True
    host = _HouStub(node)
    host.time = lambda: 1.0
    with patch.object(client, 'hou', host):
        ok, data = object.__new__(client.HoudiniMCP).cook_sample_frames(node.path(), [1, 2], 'flip_particles')
    assert ok and not node.geometry_calls and host.frame() == 17.5
    assert not data['fx_review']['findings'] and data['fx_review']['status'] == 'inconclusive'
    assert all(not row['cook_succeeded'] for row in data['frames'])


def test_cache_limits_before_loading(tmp_path):
    node, host = Mock(), Mock()
    for filename, reason in [('x.hip', 'expected_absolute_bgeo_cache'), ('absent.bgeo.sc', 'missing_cache')]:
        node.parm.return_value.evalAtFrame.return_value = str(tmp_path / filename)
        assert fx_review.cache_sample(host, node, 1, 'pyro_density')['unavailable'] == reason
    host.Geometry.assert_not_called()


def test_prepared_subgoals_include_relevant_skill_without_expanding_budget():
    from pathlib import Path
    for row in json.loads((Path(__file__).parent / 'fixtures/skill_subgoals.json').read_text(encoding='utf-8')):
        matches = list_skills(query=row['query'], subgoals=row['subgoals'], limit=3)
        assert len(matches) <= 3
        if row['expected'] is None:
            assert not matches
        else:
            assert row['expected'] in [item['name'] for item in matches]
