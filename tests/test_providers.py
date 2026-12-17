import os

import pytest

from src.client import _get_gemini_client, _get_openai_client
from src.models import resolve_model_id_from_env
from src.providers import get_provider, normalize_provider
from src.report import _configure_model

_PROVIDER_ENV_VARS = (
    "PROVIDER",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GEMINI_MODEL",
    "OPENAI_BASE_URL",
    "OPENAI_API_KEY",
    "OPENAI_MODEL",
    "OPENAI_TIMEOUT_SEC",
    "OPENAI_REASONING_EFFORT",
)


@pytest.fixture(autouse=True)
def clean_provider_env(monkeypatch):
    for name in _PROVIDER_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def test_openai_compatible_reads_generic_openai_env(monkeypatch):
    monkeypatch.setenv("PROVIDER", "openai_compatible")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.nano-gpt.com/api/v1/")
    monkeypatch.setenv("OPENAI_API_KEY", "provider-key")
    monkeypatch.setenv("OPENAI_MODEL", "vendor/model-id")

    client, model = _get_openai_client()

    assert get_provider() == "openai_compatible"
    assert model == "vendor/model-id"
    assert resolve_model_id_from_env() == "vendor/model-id"
    assert str(client.base_url).rstrip("/") == "https://api.nano-gpt.com/api/v1"
    assert client.api_key == "provider-key"


def test_unset_provider_infers_openai_compatible_from_openai_env(monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("OPENAI_MODEL", "vendor/model")

    assert get_provider() == "openai_compatible"
    assert normalize_provider("") == "openai_compatible"


def test_openai_alias_normalizes_to_openai_compatible():
    assert normalize_provider("openai") == "openai_compatible"


def test_google_key_uses_native_gemini_provider(monkeypatch):
    monkeypatch.setenv("PROVIDER", "google")
    monkeypatch.setenv("GOOGLE_API_KEY", "google-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-flash-lite")

    client, model = _get_gemini_client()

    assert get_provider() == "gemini"
    assert model == "gemini-2.5-flash-lite"
    assert client is not None


def test_missing_endpoint_settings_name_the_expected_env_vars(monkeypatch):
    monkeypatch.setenv("PROVIDER", "openai_compatible")
    monkeypatch.setenv("OPENAI_MODEL", "vendor/model")

    with pytest.raises(ValueError, match="OPENAI_BASE_URL"):
        _get_openai_client()

    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.example.com/v1")
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    with pytest.raises(ValueError, match="OPENAI_MODEL"):
        _get_openai_client()


def test_named_provider_is_not_required_and_gives_clear_error(monkeypatch):
    monkeypatch.setenv("PROVIDER", "nanogpt")

    with pytest.raises(ValueError, match="openai_compatible"):
        get_provider()


def test_report_model_override_updates_openai_model(monkeypatch):
    monkeypatch.setenv("PROVIDER", "openai_compatible")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.nano-gpt.com/api/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "provider-key")
    monkeypatch.setenv("OPENAI_MODEL", "old/model")

    model_id, provider = _configure_model("custom/provider-model")
    client, model = _get_openai_client()

    assert (model_id, provider) == ("custom/provider-model", "openai_compatible")
    assert resolve_model_id_from_env() == "custom/provider-model"
    assert model == "custom/provider-model"
    assert str(client.base_url).rstrip("/") == "https://api.nano-gpt.com/api/v1"
    assert client.api_key == "provider-key"


def test_report_resolves_registered_alias_on_openai_compatible(monkeypatch):
    monkeypatch.setenv("PROVIDER", "openai_compatible")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.nano-gpt.com/api/v1")
    monkeypatch.setenv("OPENAI_MODEL", "some/model")

    model_id, provider = _configure_model("qwen-aligned")

    assert (model_id, provider) == ("qwen3.8:27b", "openai_compatible")
    assert resolve_model_id_from_env() == "qwen3.8:27b"


def test_report_routes_registered_alias_by_spec_provider(monkeypatch):
    monkeypatch.setenv("PROVIDER", "openai_compatible")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.nano-gpt.com/api/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "provider-key")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-key")

    model_id, provider = _configure_model("lite")

    assert (model_id, provider) == ("gemini-2.5-flash-lite", "gemini")
    assert os.environ["GEMINI_MODEL"] == "gemini-2.5-flash-lite"


def test_registered_alias_with_mismatched_provider_overrides_env(monkeypatch, capsys):
    monkeypatch.setenv("PROVIDER", "gemini")

    model_id, provider = _configure_model("haiku")

    assert (model_id, provider) == ("anthropic/claude-haiku-5.5", "openai_compatible")
    assert "overriding PROVIDER=gemini" in capsys.readouterr().out
