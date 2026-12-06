import pytest

from assistant.config import DEFAULT_MCP_URL, ConfigError, Settings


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
