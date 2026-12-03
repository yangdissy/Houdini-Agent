# -*- coding: utf-8 -*-
"""Tests for governed user Skill installation."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest import mock

import pytest

from houdini_agent import skills


_DESCRIPTOR = skills._parse_skill_markdown(
    Path(__file__).resolve().parents[1]
    / "houdini_agent" / "skills" / "authoring" / "install_houdini_skill" / "SKILL.md"
)
install_houdini_skill = skills._load_descriptor_entrypoint(_DESCRIPTOR)


SOURCE = '''def run(node_path):
    return {"node_path": node_path, "ok": True}
'''
FILES = {
    "SKILL.md": '''---
{"name":"user_quality_check","category":"geometry","description":"Return a reviewed quality summary.","risk_level":"low","parameters":{"node_path":{"type":"string","description":"SOP node path.","required":true}},"entrypoint":"scripts/main.py:run"}
---
# User Quality Check
''',
    "scripts/main.py": SOURCE,
}


def test_preview_validates_without_writing(tmp_path):
    with mock.patch.object(install_houdini_skill, "_configured_user_dir", return_value=tmp_path), mock.patch.object(
        install_houdini_skill, "_builtin_skill_exists", return_value=False
    ):
        result = install_houdini_skill.run(skill_files=FILES, mode="preview")

    assert result["installed"] is False
    assert result["executed"] is False
    assert result["checks"]["syntax_valid"] is True
    assert not Path(result["target_path"]).exists()


@pytest.mark.parametrize("signature,expected", [
    ("other=None", "does not accept declared"),
    ("node_path, *, extra, **kwargs", "required parameters missing"),
    ("node_path, /", "positional-only"),
    ("*, node_path", None),
    ("**kwargs", None),
])
def test_preview_checks_keyword_signature_without_import(tmp_path, monkeypatch, signature, expected):
    monkeypatch.setattr(install_houdini_skill, "_configured_user_dir", lambda: tmp_path)
    monkeypatch.setattr(install_houdini_skill, "_builtin_skill_exists", lambda name: False)
    files = dict(FILES)
    files["scripts/main.py"] = f"raise AssertionError('imported')\ndef run({signature}): pass"
    result = install_houdini_skill.run(skill_files=files)
    if expected:
        assert expected in result["error"]
    else:
        assert result["checks"]["signature_valid"]
    assert not list(tmp_path.iterdir())


def test_preview_rejects_unknown_descriptor_fields(tmp_path):
    files = dict(FILES)
    files["SKILL.md"] = files["SKILL.md"].replace(
        '"entrypoint":"scripts/main.py:run"',
        '"entrypoint":"scripts/main.py:run","extra":true',
    )
    with mock.patch.object(install_houdini_skill, "_configured_user_dir", return_value=tmp_path):
        result = install_houdini_skill.run(skill_files=files, mode="preview")

    assert "Unknown SKILL.md frontmatter fields: extra" in result["error"]


def test_install_writes_atomically_without_importing_source(tmp_path):
    marker = tmp_path / "imported.txt"
    files = dict(FILES)
    files["scripts/main.py"] = SOURCE + f'\nPath = __import__("pathlib").Path\nPath({str(marker)!r}).write_text("imported")\n'
    with mock.patch.object(install_houdini_skill, "_configured_user_dir", return_value=tmp_path), mock.patch.object(
        install_houdini_skill, "_builtin_skill_exists", return_value=False
    ):
        result = install_houdini_skill.run(skill_files=files, mode="install")

    target = tmp_path / "user_quality_check"
    assert result["installed"] is True
    assert result["active"] is False
    assert result["executed"] is False
    assert (target / "SKILL.md").read_text(encoding="utf-8") == files["SKILL.md"]
    assert (target / "scripts" / "main.py").read_text(encoding="utf-8") == files["scripts/main.py"]
    assert not marker.exists()
    assert not (tmp_path / "user_quality_check.partial").exists()


def test_competing_install_preserves_winning_bundle(tmp_path, monkeypatch):
    winner = dict(FILES, **{"scripts/main.py": SOURCE + "\nWINNER = True\n"})
    write = install_houdini_skill._write_atomic
    monkeypatch.setattr(install_houdini_skill, "_configured_user_dir", lambda: tmp_path)
    monkeypatch.setattr(install_houdini_skill, "_builtin_skill_exists", lambda name: False)

    def publish_winner_first(target, files):
        monkeypatch.setattr(install_houdini_skill, "_write_atomic", write)
        result = install_houdini_skill.run(skill_files=winner, mode="install")
        assert result["installed"] is True
        write(target, files)

    monkeypatch.setattr(install_houdini_skill, "_write_atomic", publish_winner_first)
    loser = install_houdini_skill.run(skill_files=FILES, mode="install")
    target = tmp_path / "user_quality_check"
    assert loser["installed"] is False
    assert list(tmp_path.iterdir()) == [target]
    for relative_path, content in winner.items():
        assert (target / relative_path).read_text(encoding="utf-8") == content


def test_simultaneous_writers_publish_one_complete_bundle(tmp_path, monkeypatch):
    staged = Barrier(2, timeout=5)

    class ConcurrentBundle(dict):
        def items(self):
            staged.wait()
            return super().items()

    monkeypatch.setattr(install_houdini_skill, "_configured_user_dir", lambda: tmp_path)
    monkeypatch.setattr(install_houdini_skill, "_builtin_skill_exists", lambda name: False)
    bundles = [ConcurrentBundle(FILES) for _ in range(2)]
    for index, bundle in enumerate(bundles):
        bundle["SKILL.md"] += f"\nWriter {index}\n"
        bundle["scripts/main.py"] += f"\nWRITER = {index}\n"
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(install_houdini_skill.run, skill_files=bundle, mode="install") for bundle in bundles]
        winners = [bundle for bundle, future in zip(bundles, futures) if future.result()["installed"]]

    assert len(winners) == 1
    target = tmp_path / "user_quality_check"
    assert list(tmp_path.iterdir()) == [target]
    for path in FILES:
        assert (target / path).read_text(encoding="utf-8") == winners[0][path]


def test_install_fails_closed_without_configured_user_directory():
    with mock.patch.object(install_houdini_skill, "_configured_user_dir", return_value=None):
        result = install_houdini_skill.run(skill_files=FILES, mode="install")

    assert "user_skill_dir" in result["error"]
    assert result["installed"] is False


def test_configured_user_directory_is_initialized_for_bound_user(tmp_path):
    from houdini_agent import skills

    with mock.patch("shared.user_paths.get_repo_root", return_value=str(tmp_path)):
        skills.set_current_user("skill_tester")

        user_dir = install_houdini_skill._configured_user_dir()

    assert user_dir == tmp_path / "cache" / "users" / "skill_tester" / "skills"
    assert user_dir.is_dir()
    config = tmp_path / "cache" / "users" / "skill_tester" / "config.ini"
    assert "[skills]" in config.read_text(encoding="utf-8")


def test_install_rejects_draft_placeholder(tmp_path):
    draft = dict(FILES)
    draft["scripts/main.py"] = SOURCE.replace('return {"node_path": node_path, "ok": True}', 'return {"status": "draft"}')
    with mock.patch.object(install_houdini_skill, "_configured_user_dir", return_value=tmp_path):
        result = install_houdini_skill.run(skill_files=draft, mode="install")

    assert "Draft placeholder" in result["error"]


def test_preview_rejects_invalid_parameter_limits(tmp_path):
    invalid = dict(FILES)
    invalid["SKILL.md"] = FILES["SKILL.md"].replace(
        '"required":true}', '"required":true,"minimum":10,"maximum":1}'
    )
    with mock.patch.object(install_houdini_skill, "_configured_user_dir", return_value=tmp_path):
        result = install_houdini_skill.run(skill_files=invalid, mode="preview")

    assert "minimum cannot exceed maximum" in result["error"]


def test_install_rejects_existing_skill(tmp_path):
    with mock.patch.object(install_houdini_skill, "_configured_user_dir", return_value=tmp_path), mock.patch.object(
        install_houdini_skill, "_builtin_skill_exists", return_value=True
    ):
        result = install_houdini_skill.run(skill_files=FILES, mode="preview")

    assert "will not be overwritten" in result["error"]
    assert not (tmp_path / "user_quality_check").exists()


def test_failed_activation_keeps_source_and_rolls_back_authorization(tmp_path):
    target = tmp_path / "user_quality_check"
    (target / "scripts").mkdir(parents=True)
    (target / "SKILL.md").write_text(FILES["SKILL.md"], encoding="utf-8")
    (target / "scripts" / "main.py").write_text(SOURCE, encoding="utf-8")
    with mock.patch.object(install_houdini_skill, "_configured_user_dir", return_value=tmp_path), mock.patch.object(
        install_houdini_skill, "_activate", side_effect=RuntimeError("import failed")
    ):
        result = install_houdini_skill.run(action="activate", skill_name="user_quality_check")

    assert "remains inactive" in result["error"]
    assert result["active"] is False
    assert (target / "scripts" / "main.py").read_text(encoding="utf-8") == SOURCE


def test_activate_requires_installed_source(tmp_path):
    with mock.patch.object(install_houdini_skill, "_configured_user_dir", return_value=tmp_path):
        result = install_houdini_skill.run(action="activate", skill_name="missing_skill")

    assert "does not exist" in result["error"]


def test_install_activate_and_first_call_imports_once(tmp_path, monkeypatch):
    for attribute, value in (("_registry", {}), ("_registry_sources", {}), ("_conflicted_names", set()),
                             ("_load_diagnostics", []), ("_loaded", False)):
        monkeypatch.setattr(skills, attribute, value)
    monkeypatch.setattr(skills, "_get_user_skill_dir", lambda: tmp_path)
    monkeypatch.setattr(skills, "_prewarm_search_embedder", lambda: None)
    marker = tmp_path / "imports.txt"
    files = dict(FILES)
    files["SKILL.md"] = files["SKILL.md"].replace('"geometry"', '"docs"')
    files["scripts/main.py"] = f"with open({str(marker)!r}, 'a') as stream:\n    stream.write('I')\n" + SOURCE
    name = "user_quality_check"
    try:
        assert install_houdini_skill.run(skill_files=files, mode="install")["installed"]
        skills.reload_skills()
        assert skills.run_skill(name, {})["error_kind"] == "skill_not_found"
        assert not marker.exists()
        assert install_houdini_skill.run(action="activate", skill_name=name)["active"]
        assert any(item["name"] == name for item in skills.list_skills())
        assert not skills.is_hou_free_skill(name)
        assert not marker.exists()
        for path in ("/obj/first", "/obj/second"):
            assert skills.run_skill(name, {"node_path": path}) == {"node_path": path, "ok": True}
            assert marker.read_text() == "I"
    finally:
        skills._clear_registry()


def test_activate_imports_only_after_explicit_action(tmp_path):
    target = tmp_path / "user_quality_check"
    (target / "scripts").mkdir(parents=True)
    (target / "SKILL.md").write_text(FILES["SKILL.md"], encoding="utf-8")
    (target / "scripts" / "main.py").write_text(SOURCE, encoding="utf-8")
    with mock.patch.object(install_houdini_skill, "_configured_user_dir", return_value=tmp_path), mock.patch.object(
        install_houdini_skill, "_activate"
    ) as activate:
        result = install_houdini_skill.run(action="activate", skill_name="user_quality_check")

    activate.assert_called_once_with("user_quality_check")
    assert result["active"] is True


def test_install_does_not_require_preview(tmp_path):
    with mock.patch.object(install_houdini_skill, "_configured_user_dir", return_value=tmp_path), mock.patch.object(
        install_houdini_skill, "_builtin_skill_exists", return_value=False
    ):
        result = install_houdini_skill.run(skill_files=FILES, mode="install")

    assert result["installed"] is True
    assert (tmp_path / "user_quality_check" / "scripts" / "main.py").read_text(encoding="utf-8") == SOURCE