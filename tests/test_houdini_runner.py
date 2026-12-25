from pathlib import Path
import sys

from tests.integration.houdini_runner import IsolatedProcessRunner


REPO_ROOT = Path(__file__).resolve().parents[1]
WORKER = Path(__file__).parent / "fixtures" / "isolated_process_worker.py"


def test_success_cleans_run_directory(tmp_path):
    runner = IsolatedProcessRunner(tmp_path / "failures", timeout=5.0)

    result = runner.run(
        Path(sys.executable), [str(WORKER), "success"],
        repository_root=REPO_ROOT,
    )

    assert result.status == "passed"
    assert result.artifact_dir is None
    assert not (tmp_path / "failures").exists()


def test_failure_preserves_logs_manifest_and_isolated_environment(tmp_path):
    runner = IsolatedProcessRunner(tmp_path / "failures", timeout=5.0)

    result = runner.run(
        Path(sys.executable), [str(WORKER), "fail"],
        repository_root=REPO_ROOT,
    )

    assert result.status == "failed"
    assert result.exit_code == 7
    assert result.artifact_dir is not None
    environment = __import__("json").loads(
        (result.artifact_dir / "artifacts" / "environment.json").read_text("utf-8")
    )
    Path(environment["home"]).relative_to(result.artifact_dir)
    Path(environment["prefs"]).relative_to(result.artifact_dir)
    Path(environment["hip"]).relative_to(result.artifact_dir)
    assert Path(environment["cwd"]) == result.artifact_dir / "artifacts"
    assert (result.artifact_dir / "manifest.json").is_file()
    assert (result.artifact_dir / "stdout.log").is_file()
    assert (result.artifact_dir / "stderr.log").is_file()


def test_timeout_preserves_artifacts(tmp_path):
    runner = IsolatedProcessRunner(tmp_path / "failures", timeout=0.1)

    result = runner.run(
        Path(sys.executable), [str(WORKER), "hang"],
        repository_root=REPO_ROOT,
    )

    assert result.status == "timeout"
    assert result.artifact_dir is not None
    assert (result.artifact_dir / "manifest.json").is_file()


def test_cancel_stops_worker_before_return(tmp_path):
    import json
    import subprocess
    from unittest.mock import patch
    from houdini_agent.utils import isolated_runner
    processes = []
    start = subprocess.Popen

    def capture(*args, **kwargs):
        proc = start(*args, **kwargs)
        processes.append(proc)
        return proc

    runner = IsolatedProcessRunner(tmp_path / 'cancel', timeout=10)
    with patch.object(isolated_runner.subprocess, 'Popen', side_effect=capture):
        run = runner.run(Path(sys.executable), [str(WORKER), 'hang'], repository_root=REPO_ROOT,
                         cancelled=lambda: True)
    assert run.status == 'cancelled' and processes[0].poll() is not None
    assert json.loads((run.artifact_dir / 'manifest.json').read_text())['status'] == 'cancelled'


def test_probe_denies_code_paths_and_invalid_modes():
    from houdini_agent.utils.isolated_probe import run_probe
    from houdini_agent.utils.ai_client import HOUDINI_TOOLS
    from houdini_agent.utils.tool_registry import ToolRegistry
    registry = ToolRegistry()
    registry.register_core_tools(HOUDINI_TOOLS)
    name = 'run_isolated_probe'
    meta = registry.get_meta(name)
    assert meta.runtime == 'local' and meta.requires_confirmation and not meta.external_mcp_visible
    assert name in {s['function']['name'] for s in registry.select_tools_for_request('隔离验证 VEX')}
    for mode in ('ask', 'plan_planning'):
        assert not registry.authorize_dispatch(name, mode, 'local')['allowed']
    for args in [dict(fixture='python'), dict(fixture='vex_points', code='x'),
                 dict(fixture='hda_roundtrip', path='x'), dict(fixture='vex_points', scale=True),
                 dict(fixture='vex_points', scale=101)]:
        assert run_probe(args, lambda: False)['error'].startswith('Invalid')
