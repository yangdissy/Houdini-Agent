"""Reasoning controls are scoped to one provider, model and user turn."""
from unittest import mock

import pytest

from houdini_agent.utils.reasoning_effort import levels, preference_key, resolve, has_user_image
from houdini_agent.utils.provider_adapters import AnthropicRequestAdapter
from houdini_agent.utils.provider_normalization import normalize_openai_parameters


@pytest.mark.parametrize("provider,model,choices", [
    ("kimi_coding", "k3.2-flash", ("auto", "default", "low", "high", "max", "off")),
    ("kimi_coding", "k3.1-pro", ("auto", "default", "low", "high", "max")),
    ("deepseek", "deepseek-v4-pro", ("auto", "default", "low", "high", "max", "off")),
    ("of3d", "gpt-6.1-sol", ("auto", "default", "low", "medium", "high", "xhigh")),
    ("of3d", "gpt-6.2-sol", ("auto", "default", "low", "medium", "high")),
    ("siliconflow", "deepseek-ai/DeepSeek-V4.1-Flash", ()),
    ("custom", "gpt-6.1-sol", ()),
    ("kimi_coding", "kimi-for-coding-highspeed", ()),
])
def test_capability_filter(provider, model, choices):
    assert levels(provider, model) == choices
    assert resolve(provider, model, "invalid", "hi") is None
    for choice in choices:
        assert resolve(provider, model, choice, "复杂效果") in choices[1:]


def test_keys_use_provider_and_exact_model():
    assert len({preference_key(p, m) for p, m in (
        ("custom", "test/A"), ("custom", "test/a"), ("custom", "test_A"), ("of3d", "test/A")
    )}) == 4


@pytest.mark.parametrize("prompt,images,plan,gpt,kimi", [
    ("列出选中节点", False, False, "low", "low"),
    ("Set the size to 0.5", False, False, "low", "low"),
    ("做一个粒子拖尾", False, False, "medium", "high"),
    ("修复 VEX 报错", False, False, "high", "max"),
    ("查看这个节点", True, False, "high", "max"),
    ("list nodes", False, True, "high", "max"),
    ("按参考图还原效果", True, False, "xhigh", "max"),
    ("多版本逐帧纠偏", False, False, "xhigh", "max"),
])
def test_auto_is_bounded_by_model(prompt, images, plan, gpt, kimi):
    assert resolve("of3d", "gpt-6.1-sol", "auto", prompt, images=images, plan=plan) == gpt
    assert resolve("kimi_coding", "k3.2-flash", "auto", prompt, images=images, plan=plan) == kimi
    assert resolve("of3d", "gpt-6.2-sol", "auto", prompt, images=images, plan=plan) != "xhigh"
    assert resolve("kimi_coding", "k3.2-flash", "low", prompt, images=images, plan=plan) == "low"


def test_history_ignores_old_attachments_and_host_instructions():
    history = [{"role": "user", "content": [{"type": "image_url"}]},
               {"role": "user", "content": "[Auto-read: selected]"}]
    assert has_user_image(history)
    assert not has_user_image(history + [{"role": "user", "content": "list nodes"}])


@pytest.mark.parametrize("level", ["off", "low", "high", "max", "default"])
def test_manual_controls_for_native_providers(level):
    body = AnthropicRequestAdapter().build_payload([], "k3.2-flash", "kimi_coding", 0.17, None,
                                                   None, "auto", level != "off", True, level)
    ds = normalize_openai_parameters("deepseek", "deepseek-v4-pro", .2, None,
                                     level != "off", True, level)
    expected = None if level in ("off", "default") else level
    assert body.get("output_config", {}).get("effort") == expected
    assert "budget_tokens" not in body.get("thinking", {})
    assert ds.get("reasoning_effort") == expected
    if level == "off":
        assert body["thinking"] == ds["thinking"] == {"type": "disabled"}
    if expected:
        assert body["thinking"] == {"type": "adaptive"}
        assert ds["thinking"] == {"type": "enabled"}


def test_no_cross_provider_options():
    body = AnthropicRequestAdapter().build_payload([], "k3.1-pro", "kimi_coding", .17, None,
                                                   None, "auto", True, True, "off")
    assert body["thinking"]["type"] == "enabled"
    assert "output_config" not in body
    assert "reasoning_effort" not in normalize_openai_parameters(
        "custom", "deepseek-v4-pro", 0.2, None, True, False, "max")


@pytest.mark.parametrize("provider,model,effort", [
    ("kimi_coding", "k3.2-flash", "max"),
    ("of3d", "gpt-6.1-sol", "xhigh"),
    ("deepseek", "deepseek-flash", "low"),
])
def test_stream_payload_at_transport(monkeypatch, provider, model, effort):
    import houdini_agent.utils.ai_client as module
    monkeypatch.setattr(module, "HAS_REQUESTS", True)
    client = object.__new__(module.AIClient)
    client._http_session = mock.Mock()
    client._get_api_key = lambda provider: "local-test"
    client._max_retries = 1
    client._chunk_timeout = 30
    client._stop_event = mock.Mock()
    client._stop_event.is_set.return_value = False

    response = mock.MagicMock(status_code=400, text="test response")
    response.__enter__.return_value = response
    client._http_session.post.return_value = response
    client._stream_http_error = lambda *args: {"type": "error", "error": "test response"}
    chunks = list(client.chat_stream([{"role": "user", "content": "inspect"}], provider=provider,
                                     model=model, reasoning_effort=effort, enable_thinking=provider != "of3d"))
    assert chunks[-1]["type"] == "error"
    client._http_session.post.assert_called_once()
    payload = client._http_session.post.call_args.kwargs["json"]
    if provider == "of3d":
        assert payload["reasoning"] == {"effort": effort}
    elif provider == "kimi_coding":
        assert payload["output_config"] == {"effort": effort}
    else:
        assert payload["reasoning_effort"] == effort


@pytest.mark.houdini_integration
def test_model_effort_header(hython_executable, tmp_path):
    from pathlib import Path
    from tests.integration.houdini_runner import IsolatedProcessRunner
    root = Path(__file__).resolve().parents[1]
    run = IsolatedProcessRunner(tmp_path / "effort-ui", timeout=120).run(
        hython_executable, [str(root / "tests" / "integration" / "effort_header.py")],
        repository_root=root)
    assert run.status == "passed", run.stderr
    assert "EFFORT_QT_OK" in run.stdout
