import pytest

from assistant.config import DEFAULT_CLASSIFIER_MODEL, DEFAULT_MCP_URL, ConfigError, Settings


def test_token_is_required() -> None:
    with pytest.raises(ConfigError, match="MCP_TOKEN"):
        Settings.from_env({"MCP_TOKEN": "  "})


def test_url_has_a_local_default() -> None:
    assert Settings.from_env({"MCP_TOKEN": "tok"}).mcp_url == DEFAULT_MCP_URL


def test_token_never_shows_in_repr_or_str() -> None:
    settings = Settings.from_env({"MCP_TOKEN": "eyJ.secret.sig", "MCP_URL": "http://mcp.test/mcp"})

    assert "eyJ.secret.sig" not in repr(settings)
    assert "eyJ.secret.sig" not in str(settings)
    assert settings.mcp_token.get_secret_value() == "eyJ.secret.sig"


@pytest.mark.parametrize("var", ["LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2"])
@pytest.mark.parametrize("value", ["true", "True", "1"])
def test_langsmith_tracing_refuses_to_start(var: str, value: str) -> None:
    with pytest.raises(ConfigError, match=var):
        Settings.from_env({"MCP_TOKEN": "tok", var: value})


def test_tracing_turned_off_is_fine() -> None:
    env = {"MCP_TOKEN": "tok", "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": ""}

    assert Settings.from_env(env).mcp_token.get_secret_value() == "tok"


def test_without_an_api_key_there_is_no_model() -> None:
    assert Settings.from_env({"MCP_TOKEN": "tok", "ANTHROPIC_API_KEY": " "}).anthropic_api_key is None


def test_api_key_never_shows_in_repr_or_str() -> None:
    settings = Settings.from_env({"MCP_TOKEN": "tok", "ANTHROPIC_API_KEY": "sk-ant-secret"})

    assert "sk-ant-secret" not in repr(settings)
    assert "sk-ant-secret" not in str(settings)
    assert settings.anthropic_api_key is not None
    assert settings.anthropic_api_key.get_secret_value() == "sk-ant-secret"


def test_models_have_defaults_and_can_be_changed() -> None:
    settings = Settings.from_env({"MCP_TOKEN": "tok", "REPLY_MODEL": "claude-sonnet-5-5"})

    assert settings.classifier_model == DEFAULT_CLASSIFIER_MODEL
    assert settings.reply_model == "claude-sonnet-5-5"
